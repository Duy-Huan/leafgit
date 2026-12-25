"""Random operations on a paper's `skills/`, compared with a simple model (fixed seeds)."""

from __future__ import annotations

import json
import os
import random
import unicodedata
from pathlib import Path

import pytest

from leafgit import skill_files
from leafgit.skills_manager import SkillChanged, SkillsManager, _split_frontmatter
from leafgit.worktree_manager import create_worktree

NAMES = [
    "tone",
    "viết",
    unicodedata.normalize("NFD", "viết"),
    "a b",
    "it's",
    'say "x"',
    "50%",
    "c#",
    "[t]",
    "x&y",
    "v1.2",
    "n" * 120,
]
EXPECTED = (ValueError, OSError, SkillChanged)


def text_of(rng: random.Random) -> str:
    """A skill text with the shapes that people, agents and Windows editors write."""
    pieces = ["# T", "", "Rule one.", "---", "description: in the body", "- a", "é"]
    end = rng.choice(["\n", "\n", "\r\n"])
    head = [
        "name: tone",
        'name: "tone"',
        "description: short",
        "description: >\n  folded\n  text",
        "description: |\n  kept\n\n  text",
        'description: "two\n  lines"',
        "version: 2 # keep",
        "tags:\n- a\n- b",
        "tags: [a, b]",
        "# a comment",
        "meta:\n  description: inner",
    ]
    text = ""
    if rng.random() < 0.7:
        lines = rng.sample(head, rng.randrange(4))
        keys = [line.split(":")[0] for line in lines]
        if len(set(keys)) == len(keys):
            text = "\n".join(["---", *lines, "---", ""])
    text += "\n".join(rng.choices(pieces, k=rng.randrange(6)))
    text += rng.choice(["", "\n"])
    return rng.choice(["", "", "", "\ufeff"]) + text.replace("\n", end)


@pytest.mark.parametrize("seed", range(4))
def test_setting_a_field_keeps_the_others_and_the_body(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(150):
        text = text_of(rng)
        value = "".join(
            rng.choices(
                ["a", " ", '"', "'", ":", "#", "\\", "é", "😀", "%", "{"], k=rng.randrange(1, 8)
            )
        )
        meta, body = _split_frontmatter(text)
        try:
            out = skill_files.with_meta(text, description=value)
        except ValueError:  # what is between the first two --- is no header
            assert meta == {} and text.lstrip("\ufeff").startswith("---")
            continue
        now, after = _split_frontmatter(out)
        assert now == {**meta, "description": value}, (text, value, out)
        assert after.lstrip("\r\n") == body.lstrip("\r\n"), (text, out)
        assert skill_files.with_meta(out, description=value) == out
        if "\r\n" in text:
            assert "\n" not in out.replace("\r\n", ""), (text, out)


def on_disk(root: Path) -> dict[str, bytes]:
    top = root / "skills"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file()}


def folders_of(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in (root / "skills").rglob("*") if p.is_dir()}


def check_tree(mgr: SkillsManager, main: Path, rng: random.Random) -> None:
    """What must hold for any content of `skills/`, whoever wrote it."""
    tree = skill_files.tree(mgr)
    files = {f["path"]: f["worktree"] for f in tree["files"]}
    if mgr.worktree is None:
        assert set(files) == set(on_disk(main))
        assert set(tree["folders"]) == folders_of(main)
    own, shadowed = mgr.scan()
    listed = {s.path: s for s in [*own.values(), *shadowed]}
    for rel in files:
        if rel.lower().endswith(".md") and rel not in listed:
            inside = [s for s in listed.values() if rel.startswith(f"{s.node}/")]
            assert inside, f"{rel} is neither a skill nor a part of one"
    for rel in rng.sample(list(files), min(2, len(files))):
        worktree, doc = files[rel], skill_files.read(mgr, rel)  # whatever is shown can be opened
        root = mgr.workspace if worktree else main
        assert doc["content"].encode() == (root / rel).read_bytes() or doc["readonly"], rel
    for name in rng.sample(list(own), min(2, len(own))):
        skill = own[name]
        assert mgr.find_skill(name).path == skill.path
        assert mgr.get_skill(name).encode() == skill.file.read_bytes() or "\ufffd" in skill.content


def random_path(rng: random.Random, known: list[str]) -> str:
    if known and rng.random() < 0.6:
        rel = rng.choice(known)
        return rel if rng.random() < 0.7 else str(Path(rel).parent)
    parts = [rng.choice(["skills", "skills", "1-x", "z", "tone"])]
    parts += rng.choices(NAMES, k=rng.randrange(1, 3))
    return "/".join(parts) + rng.choice(["", "", ".md", "/SKILL.md", "/skill.md", "/refs/a.txt"])


@pytest.mark.parametrize("seed", range(2))
def test_any_sequence_of_changes_loses_nothing(sample_git_repo: Path, seed: int) -> None:
    rng = random.Random(seed)
    paper = sample_git_repo
    record = create_worktree(paper, name="draft")
    folder = paper / record.rel_path
    for step in range(40):
        mgr = SkillsManager.at(paper, rng.choice(["main", "main", record.worktree_id]))
        known = [*mgr.files(), *skill_files.tree(mgr)["folders"]]
        rel, new = random_path(rng, known), random_path(rng, known)
        before = (on_disk(paper), on_disk(folder))
        action = rng.choice(["skill", "folder", "file", "save", "move", "move", "delete", "disk"])
        try:
            if action == "skill":
                where, _, name = rel.removeprefix("skills/").rpartition("/")
                skill_files.create_skill(mgr, name, folder=where, description=rng.choice(NAMES))
            elif action == "folder":
                skill_files.create_folder(mgr, rel)
            elif action == "file":
                skill_files.write(mgr, rel, f"new {step}")
            elif action == "save":
                doc = skill_files.read(mgr, rel)
                text = f"{doc['content']}\n{step}"
                skill_files.write(mgr, rel, text, expected=doc["hash"], description="d")
            elif action == "move":
                gone = skill_files.move(mgr, rel, new)
                assert gone.startswith("skills/")
            elif action == "delete":
                goes = [f["path"] for f in skill_files.what_goes(mgr, rel)]
                skill_files.delete(mgr, rel, goes)
            else:  # an editor or an agent writes there
                root = rng.choice([paper, folder])
                path = root / (rel if rel.startswith("skills/") else f"skills/{rel}")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(
                    f"{text_of(rng)}{step}".encode(
                        rng.choice(["utf-8", "utf-8", "utf-16", "latin-1"]), "ignore"
                    )
                )
        except EXPECTED:
            assert (on_disk(paper), on_disk(folder)) == before, (action, rel, new)
        after = (on_disk(paper), on_disk(folder))
        if action == "move" and after != before:
            for was, now in zip(before, after, strict=True):
                assert len(was) == len(now), (rel, new)
                # only the `name:` of the skill that moved may differ
                assert len(set(was.values()) ^ set(now.values())) <= 2, (rel, new)
        elif action == "delete" and after != before:
            for was, now in zip(before, after, strict=True):
                assert set(now.items()) <= set(was.items())
                assert set(was) - set(now) <= set(goes)
        check_tree(mgr, paper, rng)


def test_skills_of_one_name_and_odd_files_all_show(tmp_path: Path) -> None:
    """BH01 to BH04, as the author met them."""
    mgr, top = SkillsManager(tmp_path), tmp_path / "skills"
    for rel in ("01-writing/tone.md", "tone.md", "tone/SKILL.md"):
        (top / rel).parent.mkdir(parents=True, exist_ok=True)
        (top / rel).write_text(f"# {rel}\n", encoding="utf-8")
    assert {k: v.path for k, v in mgr.repo_skills().items()} == {
        "tone": "skills/tone/SKILL.md",
        "01-writing/tone": "skills/01-writing/tone.md",
        "skills/tone.md": "skills/tone.md",
    }
    assert "tone.md" in mgr.get_skill("skills/tone.md")
    # a byte order mark, as Notepad writes it, hides neither the description nor the text
    (top / "win.md").write_bytes("\ufeff---\r\ndescription: D\r\n---\r\n# W\r\n".encode())
    assert (mgr.repo_skills()["win"].description, mgr.repo_skills()["win"].title) == ("D", "W")
    # renaming never rewrites bytes that are no UTF-8
    old = b"---\nname: old\n---\n# caf\xe9\n"
    (top / "old.md").write_bytes(old)
    skill_files.move(mgr, "old.md", "new.md")
    assert (top / "new.md").read_bytes() == old
    # a name that cannot be shown does not take the whole list with it
    (top / os.fsdecode(b"x\xe9")).mkdir()
    (top / os.fsdecode(b"x\xe9/y.md")).write_text("x", encoding="utf-8")
    json.dumps(skill_files.tree(mgr), ensure_ascii=False).encode()
    (top / "wait...md").write_text("# W\n", encoding="utf-8")
    assert skill_files.read(mgr, "skills/wait...md")["skill"] == "wait.."
