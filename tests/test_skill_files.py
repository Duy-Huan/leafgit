"""The paper's `skills/` as a tree: which version counts, live reading, and every change to it."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_context, mcp_server, skill_files
from leafgit.registry import ProjectRegistry
from leafgit.skills_manager import SkillChanged, SkillsManager
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree
from leafgit.worktree_registry import WorktreeRegistry


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def put(root: Path, rel: str, text: str) -> Path:
    path = root / "skills" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def paper(sample_git_repo: Path) -> Path:
    put(sample_git_repo, "tone.md", "# Tone\nOld.\n")
    git(sample_git_repo, "add", "-A")
    git(sample_git_repo, "commit", "-qm", "skills")
    return sample_git_repo


@pytest.fixture
def worktree(paper: Path) -> tuple[str, Path]:
    record = create_worktree(paper, name="draft")
    return record.worktree_id, paper / record.rel_path


def names(mgr: SkillsManager) -> dict[str, str]:
    return {k: v.worktree for k, v in mgr.repo_skills().items()}


def test_a_skill_file_in_any_case_and_every_change_on_disk_counts_at_once(tmp_path: Path) -> None:
    mgr = SkillsManager(tmp_path)
    assert skill_files.tree(mgr)["files"] == []
    path = put(tmp_path, "writing/abc/skill.md", "---\ndescription: First\n---\n# A\n")
    assert mgr.repo_skills()["abc"].description == "First"
    path.write_text("---\ndescription: Second\n---\n# A\n", encoding="utf-8")
    assert mgr.repo_skills()["abc"].description == "Second"
    # SKILL.md is the one that counts when both spellings are there
    put(tmp_path, "writing/abc/SKILL.md", "# Real\n")
    assert mgr.get_skill("abc") == "# Real\n" and set(mgr.repo_skills()) == {"abc"}
    assert mgr.get_skill("writing/abc") == "# Real\n"
    path.unlink()
    (path.parent / "SKILL.md").unlink()
    assert mgr.repo_skills() == {}


def test_what_is_wrong_with_a_skill_is_said(tmp_path: Path) -> None:
    put(tmp_path, "broken.md", "---\ndescription: a: b: c\n---\n# X\n")
    put(tmp_path, "open.md", "---\ndescription: never closed\n# X\n")
    put(tmp_path, "empty.md", " \n")
    put(tmp_path, "head.md", "---\ndescription: only\n---\n")
    put(tmp_path, "good.md", "# Fine\n")
    put(tmp_path, "ieee_conference.md", "# Starter copy\n")
    put(tmp_path, "node_modules/x.md", "# no\n")
    put(tmp_path, ".DS_Store", "x")
    (tmp_path / "skills" / "later").mkdir()
    tree = skill_files.tree(SkillsManager(tmp_path))
    said = {s["name"]: s["problem"] for s in tree["skills"] if s["source"] == "repo"}
    assert "cannot be read" in said["broken"] and "cannot be read" in said["open"]
    assert "empty" in said["empty"] and "no instructions" in said["head"] and said["good"] == ""
    assert [s["name"] for s in tree["shadowed"]] == ["ieee_conference"]
    assert tree["folders"] == ["skills/later"] and tree["worktree"] == ""
    assert "skills/.DS_Store" not in {f["path"] for f in tree["files"]}


def test_a_file_that_goes_while_it_is_read_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = SkillsManager(tmp_path)
    put(tmp_path, "a.md", "# A\n")
    listed = mgr.files()
    (tmp_path / "skills" / "a.md").unlink()
    assert mgr.scan(listed) == ({}, [])
    monkeypatch.setattr(mgr, "files", lambda: listed)
    tree = skill_files.tree(mgr)
    assert tree["files"] == [{"path": "skills/a.md", "worktree": "", "stamp": ""}]


def test_a_worktree_wins_only_where_it_changed_something(
    paper: Path, worktree: tuple[str, Path]
) -> None:
    wid, folder = worktree
    here, main = SkillsManager.at(paper, wid), SkillsManager.at(paper, "main")
    # main moves on: the copy the worktree started with is an old one and must not hide it
    put(paper, "tone.md", "# Tone\nNew.\n")
    assert "New." in here.get_skill("tone") and names(here) == {"tone": ""}
    # the worktree adds one: seen there (also uncommitted), and nowhere else
    put(folder, "writing/abc/SKILL.md", "# From the agent\n")
    (folder / "skills" / "leak.md").symlink_to(paper / "main.tex")
    assert names(here) == {"tone": "", "abc": "draft"} and names(main) == {"tone": ""}
    assert skill_files.tree(here)["worktree"] == "draft"
    # the same text reaches main: nothing is left to merge, so main's file is the one
    put(paper, "writing/abc/SKILL.md", "# From the agent\n")
    assert names(here)["abc"] == ""
    # active worktree by default; an unknown one means the main folder
    WorktreeRegistry(paper).set_active(wid)
    assert SkillsManager.at(paper).worktree is not None
    assert SkillsManager.at(paper, "gone").worktree is None
    (paper / ".leafgit" / "registry" / "worktrees.json").write_text("{", encoding="utf-8")
    assert SkillsManager.at(paper).worktree is None


def test_without_git_answers_the_main_skills_remain(
    paper: Path, worktree: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit import worktree_merge

    def fail(*_a: Any) -> list[str]:
        raise OSError("no git")

    monkeypatch.setattr(worktree_merge, "unmerged_files", fail)
    assert names(SkillsManager.at(paper, worktree[0])) == {"tone": ""}


def test_saving_writes_the_version_in_use(paper: Path, worktree: tuple[str, Path]) -> None:
    wid, folder = worktree
    here = SkillsManager.at(paper, wid)
    put(folder, "mine.md", "# Mine\n")
    here.save_skill("mine", "# Mine 2\n")
    assert (folder / "skills/mine.md").read_text() == "# Mine 2\n"
    assert not (paper / "skills/mine.md").exists()
    assert here.save_skill("new", "# N\n", folder="a/b")["rel_path"] == "skills/a/b/new/SKILL.md"
    assert (folder / "skills/a/b/new/SKILL.md").is_file()
    assert not (paper / "skills/a").exists()
    assert here.save_skill("new", "# N2\n", folder="a/b")["rel_path"] == "skills/a/b/new/SKILL.md"
    # an agent at work in the worktree never writes to main
    here.save_skill("tone", "# Tone\nAgent.\n")
    assert "Old." in (paper / "skills/tone.md").read_text()
    assert "Agent." in here.get_skill("tone")
    with pytest.raises(SkillChanged):
        here.save_skill("tone", "x", expected="0")
    with pytest.raises(SkillChanged):
        here.save_skill("brand-new", "x", expected="0")
    opened = here.repo_skills()["mine"].sha
    here.save_skill("mine", "# Mine 3\n", expected=opened)
    with pytest.raises(PermissionError):
        here.save_skill("ieee_conference", "x", folder="a")
    (folder / "skills" / "out").symlink_to(paper.parent)
    with pytest.raises(ValueError, match="Unsafe"):
        here.save_skill("x", "x", folder="out")


@pytest.mark.parametrize(
    "bad", ["", "/", "../x", "a/../b", "a//b", ".hidden", "a\\b", "a\x00", "a\nb", "skills"]
)
def test_unsafe_paths_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        skill_files.safe_rel(bad)


def test_the_description_is_set_and_the_rest_stays() -> None:
    text = "---\nname: a\ndescription: >\n  long\n  text\nversion: 2 # keep\n---\n\n# A\n"
    out = skill_files.with_meta(text, description='Say "no"')
    assert out == '---\nname: a\ndescription: "Say \\"no\\""\nversion: 2 # keep\n---\n\n# A\n'
    assert skill_files.with_meta("# A\n", name="x") == '---\nname: "x"\n---\n\n# A\n'
    assert skill_files.with_meta("---\n---\n# A\n", name="x") == '---\nname: "x"\n---\n# A\n'
    for broken in ("---\na: b: c\n---\n", "---\n- list\n---\n"):
        with pytest.raises(ValueError, match="cannot be read"):
            skill_files.with_meta(broken, name="x")


def test_files_are_read_and_written_with_their_hash(tmp_path: Path) -> None:
    mgr = SkillsManager(tmp_path)
    made = skill_files.create_skill(mgr, "abc", folder="writing", description="D")
    assert made["path"] == "skills/writing/abc/SKILL.md" and made["skill"] == "abc"
    assert made["description"] == "D"
    saved = skill_files.write(
        mgr, made["path"], made["content"] + "Rule\n", expected=made["hash"], description=" E "
    )
    assert saved["description"] == "E" and "Rule" in saved["content"]
    with pytest.raises(SkillChanged, match="changed"):
        skill_files.write(mgr, made["path"], "x", expected=made["hash"])
    with pytest.raises(SkillChanged, match="no longer"):
        skill_files.write(mgr, "writing/abc/gone.md", "x", expected="1")
    # a further file belongs to the skill and is no skill of its own
    ref = skill_files.write(mgr, "writing/abc/references/a.md", "ref")
    assert ref["skill"] == "" and set(mgr.repo_skills()) == {"abc"}
    with pytest.raises(FileExistsError):
        skill_files.write(mgr, "writing/abc/references", "x")
    with pytest.raises(ValueError, match="too large"):
        skill_files.write(mgr, "big.md", "x" * (skill_files.MAX_FILE_BYTES + 1))
    with pytest.raises(FileNotFoundError):
        skill_files.read(mgr, "nope.md")
    top = tmp_path / "skills"
    (top / "a.bin").write_bytes(b"\xff\xfe")
    (top / "b.bin").write_bytes(b"a\x00b")
    (top / "c.txt").write_bytes(b"x" * (skill_files.MAX_FILE_BYTES + 1))
    said = [skill_files.read(mgr, n)["readonly"] for n in ("a.bin", "b.bin", "c.txt")]
    assert "not a text" in said[0] and "not a text" in said[1] and "too large" in said[2]
    (top / "link.md").symlink_to(top / "c.txt")
    with pytest.raises(ValueError, match="is a link"):
        skill_files.write(mgr, "link.md", "x", expected="y")


def test_new_skills_and_folders_take_no_used_name(tmp_path: Path) -> None:
    mgr = SkillsManager(tmp_path)
    copy = skill_files.create_skill(mgr, "my-figures", source="tikz_diagram")
    assert 'name: "my-figures"' in copy["content"] and copy["description"]
    assert skill_files.create_folder(mgr, "writing/deep") == "skills/writing/deep"
    put(tmp_path, "flat.md", "# F\n")
    for name, error in (
        ("my-figures", FileExistsError),
        ("flat", FileExistsError),
        ("writing", FileExistsError),
        ("tikz_diagram", PermissionError),
        ("a/b", ValueError),
    ):
        with pytest.raises(error):
            skill_files.create_skill(mgr, name)
    with pytest.raises(FileNotFoundError):
        skill_files.create_skill(mgr, "x", source="no-such-core")
    with pytest.raises(ValueError, match="inside another"):
        skill_files.create_skill(mgr, "x", folder="my-figures")
    with pytest.raises(ValueError, match="get their folder"):
        skill_files.create_folder(mgr, "my-figures/refs")


def test_move_and_rename(tmp_path: Path) -> None:
    mgr = SkillsManager(tmp_path)
    skill_files.create_skill(mgr, "abc", folder="a")
    put(tmp_path, "a/abc/refs/x.md", "x")
    put(tmp_path, "flat.md", "---\nname: other\n---\n# Flat\n")
    assert skill_files.move(mgr, "a/abc", "b/new") == "skills/b/new"
    assert 'name: "new"' in mgr.get_skill("new")
    assert skill_files.move(mgr, "flat.md", "b/tone") == "skills/b/tone.md"
    assert "name: other" in mgr.get_skill("tone")  # it never was the file's name
    assert skill_files.move(mgr, "b/new/refs/x.md", "b/new/y.md") == "skills/b/new/y.md"
    assert skill_files.move(mgr, "b/tone.md", "b/tone.md") == "skills/b/tone.md"
    skill_files.move(mgr, "b/tone.md", "tone.md")
    skill_files.move(mgr, "tone.md", "ftone")
    assert set(mgr.repo_skills()) == {"new", "ftone"}
    skill_files.create_folder(mgr, "c")
    for old, new, error in (
        ("b", "b/c", ValueError),
        ("b/new/SKILL.md", "b/new/x.md", ValueError),
        ("b/new", "b/ieee_conference", PermissionError),
        ("ftone.md", "b/new/ftone", ValueError),
        ("b/new", "ftone", FileExistsError),
        ("b/new/y.md", "ftone.md", FileExistsError),
        ("c", "b", FileExistsError),
        ("c", "b/new/c", ValueError),
        ("ghost", "x", FileNotFoundError),
    ):
        with pytest.raises(error):
            skill_files.move(mgr, old, new)
    assert skill_files.move(mgr, "b", "z") == "skills/z" and "new" in mgr.repo_skills()


def test_deleting_names_what_goes(paper: Path) -> None:
    mgr = SkillsManager(paper)
    assert skill_files.what_goes(mgr, "tone.md") == [{"path": "skills/tone.md", "committed": True}]
    put(paper, "tone.md", "# changed\n")
    put(paper, "a/abc/SKILL.md", "# A\n")
    put(paper, "a/abc/.hidden", "x")
    assert skill_files.what_goes(mgr, "tone.md")[0]["committed"] is False
    goes = [f["path"] for f in skill_files.what_goes(mgr, "a/abc")]
    assert goes == ["skills/a/abc/.hidden", "skills/a/abc/SKILL.md"]
    with pytest.raises(ValueError, match="not empty"):
        skill_files.what_goes(mgr, "a")
    with pytest.raises(ValueError, match="Delete the skill"):
        skill_files.what_goes(mgr, "a/abc/SKILL.md")
    put(paper, "a/abc/refs/late.md", "x")
    with pytest.raises(SkillChanged):
        skill_files.delete(mgr, "a/abc", goes)
    skill_files.delete(mgr, "a/abc/refs", ["skills/a/abc/refs/late.md"])
    skill_files.delete(mgr, "a/abc", goes)
    skill_files.delete(mgr, "a", [])
    skill_files.delete(mgr, "tone.md", ["skills/tone.md"])
    assert mgr.files() == {}


def test_nothing_is_known_to_be_committed_without_git(tmp_path: Path) -> None:
    put(tmp_path, "a.md", "# A\n")
    assert skill_files.what_goes(SkillsManager(tmp_path), "a.md")[0]["committed"] is False


def test_what_a_worktree_still_holds(paper: Path, worktree: tuple[str, Path]) -> None:
    wid, folder = worktree
    mgr = SkillsManager.at(paper, wid)
    put(folder, "w/abc/SKILL.md", "# A\n")
    with pytest.raises(FileExistsError, match="skills/w exists"):
        skill_files.create_folder(mgr, "w")
    # a file added to the skill goes where the skill is
    assert skill_files.write(mgr, "w/abc/more.md", "x")["worktree"] == "draft"
    assert (folder / "skills/w/abc/more.md").is_file()
    assert skill_files.move(mgr, "w/abc", "w/xyz") == "skills/w/xyz"
    assert (folder / "skills/w/xyz/more.md").is_file()
    put(paper, "w/other.md", "# O\n")
    with pytest.raises(ValueError, match="partly in a worktree"):
        skill_files.move(mgr, "w", "v")
    put(folder, "tone.md", "# Tone\nAgent.\n")
    with pytest.raises(ValueError, match="version in the main folder"):
        skill_files.what_goes(mgr, "tone.md")


def test_what_is_made_in_a_worktree_reaches_main_with_the_merge(
    config_dir: Path, paper: Path, worktree: tuple[str, Path]
) -> None:
    ProjectRegistry(config_dir).add_project("paper", paper, "")
    wid, folder = worktree
    api, url = TestClient(create_app(config_dir=config_dir)), "/api/skill-files"

    def seen(where: str) -> dict[str, str]:
        skills = api.get("/api/skills", params={"worktree": where}).json()["skills"]
        return {s["id"]: s["worktree"] for s in skills if s["source"] == "repo"}

    body = {"name": "abc", "folder": "w", "worktree": wid}
    assert api.post(f"{url}/skill", json=body).json()["worktree"] == "draft"
    tone = api.get(url, params={"path": "tone.md", "worktree": wid}).json()
    edit = {"path": "tone.md", "content": "# Tone\nMine.\n", "expected": tone["hash"]}
    assert api.put(url, json={**edit, "worktree": wid}).json()["worktree"] == "draft"
    assert api.post(f"{url}/folder", json={"path": "e", "worktree": wid}).status_code == 201
    assert not (paper / "skills/w").exists() and not (paper / "skills/e").exists()
    assert "Old." in (paper / "skills/tone.md").read_text()
    assert seen(wid) == {"abc": "draft", "tone": "draft"} and seen("main") == {"tone": ""}
    assert "skills/e" in skill_files.tree(SkillsManager.at(paper, wid))["folders"]
    gone = {"path": "e", "files": [], "worktree": wid}
    assert (
        api.post(f"{url}/delete", json=gone).status_code == 200
        and not (folder / "skills/e").exists()
    )

    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "skills")
    merged = api.post(f"/api/worktrees/{wid}/merge", json={})
    assert merged.status_code == 200, merged.text
    assert seen("main") == {"abc": "", "tone": ""} == seen(wid)
    assert "Mine." in (paper / "skills/tone.md").read_text()


def test_the_text_a_worktree_started_with_cannot_replace_a_newer_one(
    paper: Path, worktree: tuple[str, Path]
) -> None:
    put(paper, "tone.md", "# Tone\nNew.\n")
    here = SkillsManager.at(paper, worktree[0])
    opened = skill_files.read(here, "tone.md")["hash"]
    with pytest.raises(ValueError, match="main has a newer one"):
        skill_files.write(here, "tone.md", "# Tone\nOld.\n", expected=opened)


def test_agents_see_and_save_the_skills_of_their_worktree(
    config_dir: Path, paper: Path, worktree: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    ProjectRegistry(config_dir).add_project("paper", paper, "")
    wid, folder = worktree
    monkeypatch.setenv("LEAFGIT_WORKTREE_ID", wid)
    saved = mcp_server.save_paper_skill("abc", "# From MCP\n", folder="writing")
    assert saved["rel_path"] == "skills/writing/abc/SKILL.md"
    assert (folder / saved["rel_path"]).is_file() and not (paper / saved["rel_path"]).exists()
    assert "From MCP" in mcp_server.get_paper_skill("abc")["content"]
    listed = {s["id"]: s["worktree"] for s in mcp_server.list_paper_skills()["skills"]}
    assert listed["abc"] == "draft"
    assert agent_context.list_project_skills(paper, wid) == ["abc", "tone"]
    assert agent_context.list_project_skills(paper) == ["tone"]


def test_web_routes(config_dir: Path, paper: Path, worktree: tuple[str, Path]) -> None:
    ProjectRegistry(config_dir).add_project("paper", paper, "")
    wid, folder = worktree
    api = TestClient(create_app(config_dir=config_dir))
    put(folder, "agent.md", "# Agent\n")
    seen = api.get("/api/skills", params={"worktree": wid}).json()
    assert "agent" in {s["id"] for s in seen["skills"]} and seen["worktree"] == "draft"
    main = api.get("/api/skills", params={"worktree": "main"}).json()
    assert "agent" not in {s["id"] for s in main["skills"]}

    url = "/api/skill-files"
    made = api.post(f"{url}/skill", json={"name": "abc", "folder": "w", "description": "D"})
    assert made.status_code == 201
    doc = made.json()
    assert api.post(f"{url}/skill", json={"name": "abc", "folder": "w"}).status_code == 409
    assert api.post(f"{url}/skill", json={"name": "ieee_conference"}).status_code == 403
    assert api.post(f"{url}/folder", json={"path": "../x"}).status_code == 400
    assert api.post(f"{url}/folder", json={"path": "empty"}).json() == {"path": "skills/empty"}
    assert api.get(url, params={"path": "nope.md"}).status_code == 404
    assert api.get(url, params={"path": doc["path"]}).json()["hash"] == doc["hash"]
    body = {"path": doc["path"], "content": "# New\n", "expected": doc["hash"]}
    assert api.put(url, json=body).json()["content"] == "# New\n"
    assert api.put(url, json=body).status_code == 409
    moved = api.post(f"{url}/move", json={"path": "skills/w/abc", "new_path": "skills/w/xyz"})
    assert moved.json() == {"path": "skills/w/xyz"}
    goes = api.get(f"{url}/deletion", params={"path": "skills/w/xyz"}).json()["files"]
    assert goes == [{"path": "skills/w/xyz/SKILL.md", "committed": False}]
    gone = {"path": "skills/w/xyz", "files": [f["path"] for f in goes]}
    assert api.post(f"{url}/delete", json=gone).status_code == 200
    # a chat gets the skills of its own worktree, and what the file says when it is sent
    turn = {
        "provider": "claude",
        "prompt": "x",
        "run": False,
        "skills": [{"id": "agent"}],
        "session_title": "s",
    }
    send = "/api/remote-sync/dispatch"
    assert api.post(send, json={**turn, "worktree_id": "main"}).status_code == 404
    assert api.post(send, json={**turn, "worktree_id": wid}).json()["skills"] == ["agent"]

    # two skills of one name are told apart by their path
    put(paper, "z/tone.md", "# Second\n")
    assert api.get("/api/skills/z/tone").json()["content"] == "# Second\n"
    assert api.put("/api/skills/z/tone", json={"content": "y", "expected": "0"}).status_code == 409
    assert api.delete("/api/skills/z/tone").status_code == 200


def test_skill_md_is_not_renamed_alone(tmp_path: Path) -> None:
    mgr = SkillsManager(tmp_path)
    skill_files.create_skill(mgr, "abc")
    with pytest.raises(ValueError, match="Rename the folder instead"):
        skill_files.move(mgr, "skills/abc/SKILL.md", "skills/abc/other.md")
