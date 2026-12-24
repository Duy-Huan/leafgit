"""The tree of a paper's `skills/` folder: folders, skills and the files that belong to them.

`skills_manager.py` decides what a skill is and which version counts (main or a worktree); this
module creates, changes, moves and deletes. Only the author does so (Web UI, terminal): the MCP
tools reach `SkillsManager.save_skill` and nothing else here.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from leafgit.fsutil import atomic_write_text, one_writer
from leafgit.skills_manager import (
    FRONTMATTER,
    NOT_SKILLS,
    NOT_UTF8,
    SKILL_FILE,
    SKILLS_DIR_NAME,
    Skill,
    SkillChanged,
    SkillsManager,
    _split_frontmatter,
    core_skill,
    file_hash,
    is_locked_name,
)
from leafgit.worktree_manager import _git

MAX_FILE_BYTES = 1_000_000


def safe_rel(rel: str) -> str:
    """`skills/...` of a path given with or without the `skills/`; ValueError when it is unsafe."""
    parts = [p.strip() for p in rel.strip().strip("/").split("/")]
    if parts[0] == SKILLS_DIR_NAME:
        parts = parts[1:]
    for part in parts:
        if not part or part.startswith(".") or re.search(r"[\\\x00-\x1f\x7f]", part):
            raise ValueError(f"'{rel}' is not a name for a file or folder in skills/.")
    if not parts:
        raise ValueError("Give a name.")
    return "/".join([SKILLS_DIR_NAME, *parts])


def _listed(mgr: SkillsManager, rel: str) -> str:
    """A path as the tree shows it, also one that LeafGit would not give; else `safe_rel`."""
    return rel if rel in mgr.files() else safe_rel(rel)


def _place(root: Path, rel: str) -> Path:
    """The path of `rel` in one copy of the paper; nothing is written or moved through a link."""
    top = (root / SKILLS_DIR_NAME).resolve()
    path = root / rel
    if path.resolve() != top / PurePosixPath(rel).relative_to(SKILLS_DIR_NAME):
        raise ValueError(f"{rel} is a link. Change it where it points to.")
    return path


def _root_of(mgr: SkillsManager, worktree: str) -> Path:
    return mgr.workspace if worktree else mgr.repo_path


def _skill_at(mgr: SkillsManager, rel: str) -> Skill | None:
    """The skill whose folder or file is `rel`, also one that a Core skill hides."""
    skills, shadowed = mgr.scan()
    return next((s for s in [*skills.values(), *shadowed] if rel in (s.node, s.path)), None)


def _owner(mgr: SkillsManager, rel: str) -> Skill | None:
    """The folder skill that a file belongs to."""
    skills, shadowed = mgr.scan()
    inside = [s for s in [*skills.values(), *shadowed] if rel.startswith(f"{s.node}/")]
    return max(inside, key=lambda s: len(s.node), default=None)


def _stamp(path: Path) -> str:
    """Changes with the file, so that the page sees an edit of any of them in the list."""
    try:
        stat = path.stat()
    except OSError:
        return ""
    return f"{stat.st_mtime_ns}-{stat.st_size}-{stat.st_ino}"


def tree(mgr: SkillsManager) -> dict[str, Any]:
    """Everything the page shows: the skills, all folders and files, and what is not used."""
    listed = mgr.files()
    own, shadowed = mgr.scan(listed)
    files = [
        {"path": rel, "worktree": worktree, "stamp": _stamp(path)}
        for rel, (path, worktree) in listed.items()
    ]
    folders = {
        parent.as_posix()
        for f in files
        for parent in PurePosixPath(str(f["path"])).parents
        if len(parent.parts) > 1
    }
    for root in {mgr.repo_path, mgr.workspace}:  # the empty ones too; a worktree's only then
        for top, dirs, _names in os.walk(root / SKILLS_DIR_NAME):
            dirs[:] = [d for d in dirs if d not in NOT_SKILLS and not d.startswith(".")]
            folders |= {
                Path(top, d).relative_to(root).as_posix()
                for d in dirs
                if root == mgr.repo_path or not any(Path(top, d).iterdir())
            }
    return {
        "skills": mgr.list_skills(own),
        "shadowed": [{"name": s.id, "path": s.path, "worktree": s.worktree} for s in shadowed],
        "folders": sorted(f for f in folders if not NOT_UTF8.search(f)),
        "files": files,
        "worktree": mgr.worktree.name if mgr.worktree else "",
    }


def read(mgr: SkillsManager, rel: str) -> dict[str, Any]:
    """One file as it is now, with the hash that a save must bring back."""
    rel = _listed(mgr, rel)
    found = mgr.files().get(rel)
    if found is None:
        raise FileNotFoundError(f"{rel} does not exist.")
    path, worktree = found
    data = path.read_bytes()
    text, why = "", ""
    if len(data) > MAX_FILE_BYTES:
        why = "This file is too large to edit here."
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            why = "This is not a text file."
        if "\x00" in text:
            text, why = "", "This is not a text file."
    skill = _skill_at(mgr, rel)
    return {
        "path": rel,
        "content": text,
        "hash": file_hash(data),
        "worktree": worktree,
        "readonly": why,
        "skill": skill.id if skill else "",
        "description": skill.description if skill else "",
        "problem": skill.problem if skill else "",
    }


def with_meta(text: str, **fields: str) -> str:
    """`text` with these frontmatter fields set and every other line as it was."""
    match = FRONTMATTER.match(text)
    end = "\r\n" if "\r\n" in text else "\n"
    lines = {k: f"{k}: {json.dumps(v, ensure_ascii=False)}{end}" for k, v in fields.items()}
    if match is None:
        mark = "\ufeff" if text.startswith("\ufeff") else ""
        head = "".join(lines.values())
        return f"{mark}---{end}{head}---{end}{end}{text.removeprefix(mark)}"
    opened, head, closed = match[1], match[2] or "", match[3]
    try:
        broken = not isinstance(yaml.safe_load(head) or {}, dict)
    except yaml.YAMLError:
        broken = True
    if broken:
        raise ValueError("The lines between --- at the top cannot be read. Correct them first.")
    for key, line in lines.items():
        # The field with the lines that continue it (a folded or a quoted text).
        old = re.compile(rf"^{re.escape(key)}[ \t]*:.*\n(?:[ \t]+.*\n|[ \t]*\r?\n(?=[ \t]))*", re.M)
        head = old.sub(lambda _m, new=line: new, head, count=1) if old.search(head) else head + line
    return f"{opened}{head}{closed}{text[match.end() :]}"


@one_writer(lambda mgr, *_args, **_more: mgr.repo_path)
def write(
    mgr: SkillsManager,
    rel: str,
    content: str,
    *,
    expected: str = "",
    description: str | None = None,
) -> dict[str, Any]:
    """Save a file, or add one to a skill (`expected` empty). SkillChanged if it moved on.

    In a worktree it is saved there, also when the version that was opened is main's.
    """
    rel = _listed(mgr, rel)
    found = mgr.files().get(rel)
    if found is not None:
        _place(_root_of(mgr, found[1]), rel)
    path = _place(mgr.workspace, rel)
    now = file_hash(found[0].read_bytes()) if found else ""
    if now != expected:
        raise SkillChanged(
            f"{rel} changed since you opened it." if now else f"{rel} no longer exists."
        )
    if description is not None:
        content = with_meta(content, description=description.strip())
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("The text is too large for a file in skills/.")
    if path.is_dir():
        raise FileExistsError(f"{rel} is a folder.")
    atomic_write_text(path, content)
    saved = read(mgr, rel)
    if saved["hash"] != file_hash(content.encode("utf-8")):
        # The text the worktree started with: that is no change of the worktree, so main counts.
        raise ValueError(
            f"This is the text {rel} had when the worktree was made, and main has a newer one. "
            "Change it in the main folder."
        )
    return saved


def _refuse_core_name(rel: str) -> None:
    name = PurePosixPath(rel).name.removesuffix(".md")
    if is_locked_name(name):
        raise PermissionError(f"'{name}' is the name of a Core skill. Choose another one.")


def _refuse_taken(mgr: SkillsManager, rel: str) -> None:
    """Nothing may lie at `rel`, as a file, a folder or the other form of the same skill."""
    node = rel.removesuffix(".md")
    for taken in (node, f"{node}.md"):
        if any((root / taken).exists() for root in (mgr.repo_path, mgr.workspace)):
            raise FileExistsError(f"{taken} exists already.")


@one_writer(lambda mgr, *_args, **_more: mgr.repo_path)
def create_skill(
    mgr: SkillsManager, name: str, *, folder: str = "", description: str = "", source: str = ""
) -> dict[str, Any]:
    """A new folder skill in the workspace, empty or a copy of the Core skill `source`."""
    if "/" in name:
        raise ValueError("Give the name alone and choose its folder.")
    node = safe_rel(f"{folder}/{name}" if folder.strip("/ ") else name).removesuffix(".md")
    _refuse_core_name(node)
    _refuse_taken(mgr, node)
    if _owner(mgr, node):
        raise ValueError("A skill cannot lie inside another skill.")
    title = PurePosixPath(node).name
    if source:
        core = core_skill(source)
        if core is None:
            raise FileNotFoundError(f"There is no Core skill '{source}'.")
        text = with_meta(core.content, name=title, description=description or core.description)
    else:
        text = with_meta(f"# {title}\n\n", name=title, description=description.strip())
    atomic_write_text(_place(mgr.workspace, f"{node}/{SKILL_FILE}"), text)
    return read(mgr, f"{node}/{SKILL_FILE}")


@one_writer(lambda mgr, *_args, **_more: mgr.repo_path)
def create_folder(mgr: SkillsManager, rel: str) -> str:
    rel = safe_rel(rel)
    _refuse_taken(mgr, rel)
    if _owner(mgr, rel):
        raise ValueError("Files of a skill get their folder when you add the file.")
    _place(mgr.workspace, rel).mkdir(parents=True)
    return rel


def _entry(mgr: SkillsManager, rel: str) -> tuple[Path, str, list[str]]:
    """(path, worktree, files) of a file or folder that can be moved or deleted as a whole."""
    files = mgr.files()
    held = [f for f in files if f == rel or f.startswith(f"{rel}/")]
    copies = {files[f][1] for f in held}
    if len(copies) > 1:
        raise ValueError(f"{rel} is partly in a worktree that is not merged yet. Merge it first.")
    worktree = next(iter(copies), "")
    if worktree and any((mgr.repo_path / f).exists() for f in held):
        raise ValueError(f"{rel} has a version in the main folder too. Merge the worktree first.")
    if not held and not (mgr.repo_path / rel).exists() and mgr.worktree:
        worktree = mgr.worktree.name  # an empty folder that was made there
    path = _place(_root_of(mgr, worktree), rel)
    if not path.exists():
        raise FileNotFoundError(f"{rel} does not exist.")
    return path, worktree, held


@one_writer(lambda mgr, *_args, **_more: mgr.repo_path)
def move(mgr: SkillsManager, rel: str, new_rel: str) -> str:
    """Rename or move a folder, a skill (its folder or its .md file) or a file; the new path."""
    rel, new_rel = _listed(mgr, rel), safe_rel(new_rel)
    path, worktree, _files = _entry(mgr, rel)
    skill = _skill_at(mgr, rel)
    if path.is_file() and rel.lower().endswith(".md") and not new_rel.lower().endswith(".md"):
        new_rel += ".md"
    if new_rel == rel:
        return rel
    if new_rel.startswith(f"{rel}/"):
        raise ValueError("A folder cannot be moved into itself.")
    if skill is not None and skill.path == rel != skill.node:
        raise ValueError(f"{SKILL_FILE} makes its folder a skill. Rename the folder instead.")
    if skill is not None:
        _refuse_core_name(new_rel)
    target_owner = _owner(mgr, new_rel)
    if target_owner and (skill or path.is_dir() and target_owner != _owner(mgr, rel)):
        raise ValueError("A skill cannot lie inside another skill.")
    if skill is not None or path.is_dir():
        _refuse_taken(mgr, new_rel)
    target = _place(_root_of(mgr, worktree), new_rel)
    if target.exists() or new_rel in mgr.files():
        raise FileExistsError(f"{new_rel} exists already.")
    target.parent.mkdir(parents=True, exist_ok=True)
    path.rename(target)
    if skill is not None:
        _rename_inside(target, skill, PurePosixPath(new_rel).name.removesuffix(".md"))
    return new_rel


def _rename_inside(target: Path, skill: Skill, new_name: str) -> None:
    """The `name:` of a skill follows its folder when it said the same before."""
    old = PurePosixPath(skill.id).name
    file = target / PurePosixPath(skill.path).name if target.is_dir() else target
    whole = "\ufffd" not in skill.content  # else not UTF-8: writing it would lose its letters
    if whole and _split_frontmatter(skill.content)[0].get("name") == old:
        atomic_write_text(file, with_meta(skill.content, name=new_name))


def what_goes(mgr: SkillsManager, rel: str) -> list[dict[str, Any]]:
    """The files a deletion takes, and whether Git still holds each of them as it is now."""
    rel = _listed(mgr, rel)
    path, worktree, held = _entry(mgr, rel)
    skill = _skill_at(mgr, rel)
    if skill is not None and rel != skill.node:
        raise ValueError(f"{SKILL_FILE} makes its folder a skill. Delete the skill instead.")
    if path.is_dir() and skill is None and held and _owner(mgr, rel) is None:
        raise ValueError(f"{rel} is not empty. Move or delete its skills first.")
    root = _root_of(mgr, worktree)
    if path.is_dir():  # also what the tree does not show, such as hidden files
        held = sorted(p.relative_to(root).as_posix() for p in path.rglob("*") if not p.is_dir())
    out = _git(root, "ls-files", "-z", "--", rel, check=False)
    dirty = _git(root, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--", rel, check=False)
    safe = set(out.stdout.split("\0")) - set(dirty.stdout.split("\0"))
    if dirty.returncode:  # no commit yet, or no Git at all
        safe = set()
    return [{"path": f, "committed": f in safe} for f in held]


@one_writer(lambda mgr, *_args, **_more: mgr.repo_path)
def delete(mgr: SkillsManager, rel: str, files: list[str]) -> None:
    """Delete a file, a skill or an empty folder; `files` is what the author agreed to lose."""
    rel = _listed(mgr, rel)
    if sorted(files) != sorted(f["path"] for f in what_goes(mgr, rel)):
        raise SkillChanged(f"The files of {rel} changed meanwhile. Look again.")
    path = _entry(mgr, rel)[0]
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
