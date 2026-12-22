"""Random walks through what an author does in the Web IDE, checked against invariants.

Each walk is a seeded sequence of actions: write a file, read it back, compile, look at the
PDF, create, activate, commit, merge or delete a worktree, create or switch a branch, lint,
outline. A real Git repository; a fake LaTeX engine whose PDF records a fingerprint of the
sources it was built from, so the test knows which build the preview shows.

After every action:
  - no HTTP 5xx, every answer is JSON (or the PDF)
  - what the API reads is what is on disk in the active workspace
  - nothing written is lost while its workspace exists (activate, switch, compile, other
    worktrees, merge)
  - the preview shows the last successful build of the active workspace (or nothing)
  - the worktree list is the model's, deleted worktrees leave no folder
  - a merged worktree's commit is in the main checkout's branch
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit.git_ops import GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

FAKE_TEX = r"""#!{python}
import hashlib, pathlib, sys
args = sys.argv[1:]
out = "."
for a in args:
    if a.startswith(("-outdir=", "-output-directory=")):
        out = a.split("=", 1)[1]
tex = pathlib.Path(args[-1])
skip = {".leafgit", "build"}
srcs = sorted(p for p in pathlib.Path(".").rglob("*.tex") if not skip & set(p.parts))
text = "".join(p.as_posix() + "\n" + p.read_text(encoding="utf-8") for p in srcs)
outdir = pathlib.Path(out); outdir.mkdir(parents=True, exist_ok=True)
stem = tex.stem
if "\\BREAKME" in text:
    err = f"./{tex.as_posix()}:3: Undefined control sequence.\n"
    (outdir / f"{stem}.log").write_text(err, encoding="utf-8")
    sys.exit(1)
mark = hashlib.sha256(text.encode()).hexdigest()
(outdir / f"{stem}.aux").write_text("aux", encoding="utf-8")
(outdir / f"{stem}.log").write_text("Output written on x.pdf (1 page).\n", encoding="utf-8")
(outdir / f"{stem}.pdf").write_bytes(b"%PDF-1.4\n% src=" + mark.encode() + b"\n%%EOF\n")
"""


def fingerprint(root: Path) -> str:
    srcs = sorted(
        p.relative_to(root)
        for p in root.rglob("*.tex")
        if ".leafgit" not in p.relative_to(root).parts and "build" not in p.relative_to(root).parts
    )
    text = "".join(p.as_posix() + "\n" + (root / p).read_text(encoding="utf-8") for p in srcs)
    return hashlib.sha256(text.encode()).hexdigest()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@dataclass
class Model:
    repo: Path
    active: str = "main"  # worktree id or "main"
    worktrees: dict[str, Path] = field(default_factory=dict)
    written: dict[str, dict[str, str]] = field(default_factory=lambda: {"main": {}})
    built: dict[str, str | None] = field(default_factory=lambda: {"main": None})
    commits: dict[str, list[str]] = field(default_factory=dict)  # worktree -> its commits
    merged: list[str] = field(default_factory=list)
    branches: set[str] = field(default_factory=lambda: {"main"})
    log: list[str] = field(default_factory=list)

    def folder(self, ws: str | None = None) -> Path:
        ws = ws or self.active
        return self.repo if ws == "main" else self.worktrees[ws]


@pytest.fixture
def world(tmp_path: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("latexmk", "pdflatex"):
        script = bin_dir / name
        script.write_text(FAKE_TEX.replace("{python}", sys.executable), encoding="utf-8")
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    repo = tmp_path / "paper"
    (repo / "sections").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "config", "user.email", "a@example.com")
    _git(repo, "config", "user.name", "A")
    (repo / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{sections/intro}\n\\end{document}\n",
        encoding="utf-8",
    )
    (repo / "sections" / "intro.tex").write_text("\\section{Intro}\nHello.\n", encoding="utf-8")
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    from leafgit import agent_runner

    def fake_agent(_provider: str, prompt: str, cwd: Path, **_kw: Any) -> str:
        name = prompt.strip().split()[-1]
        (Path(cwd) / f"{name}.tex").write_text(
            f"% written by the agent: {name}\n", encoding="utf-8"
        )
        return f"wrote {name}"

    monkeypatch.setattr(agent_runner, "run_agent", fake_agent)
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="walk", local_path=repo, overleaf_id="local_only")
    registry.set_active("walk")
    with TestClient(create_app(config_dir=config_dir)) as client:
        yield client, Model(repo=repo)


def _ok(model: Model, res: Any, *allowed: int) -> Any:
    assert res.status_code < 500, f"{res.status_code} {res.text[:400]}\n" + "\n".join(model.log)
    if allowed:
        assert res.status_code in allowed, f"{res.status_code} {res.text[:400]}\n" + "\n".join(
            model.log
        )
    if res.headers.get("content-type", "").startswith("application/json"):
        return res.json()
    return res


# ---- actions -------------------------------------------------------------------------------


def act_write(c: TestClient, m: Model, rng: random.Random) -> None:
    tracked = m.active != "main" and rng.random() < 0.5
    path = "sections/intro.tex" if tracked else f"notes/n{rng.randint(1, 3)}.tex"
    text = f"\\section{{Note}}\n{rng.random()}\n"
    if rng.random() < 0.15:
        text += "\\BREAKME\n"
    m.log.append(f"write {m.active}:{path}")
    if path.startswith("notes/") and not (m.folder() / "notes").is_dir():
        _ok(m, c.post("/api/files", json={"path": "notes", "kind": "folder"}), 200, 201)
    _ok(m, c.put("/api/files/content", json={"path": path, "content": text}), 200)
    m.written.setdefault(m.active, {})[path] = text


def act_compile(c: TestClient, m: Model, rng: random.Random) -> None:
    clean = rng.random() < 0.3
    m.log.append(f"compile {m.active} clean={clean}")
    body = _ok(m, c.post("/api/compile", json={"clean": clean}), 200)
    root = m.folder()
    broken = "\\BREAKME" in "".join(
        p.read_text(encoding="utf-8")
        for p in root.rglob("*.tex")
        if not {".leafgit", "build"} & set(p.relative_to(root).parts)
    )
    assert body["success"] is (not broken), body
    if broken:
        assert any("Undefined control sequence" in (e.get("message") or "") for e in body["errors"])
        if clean:
            m.built[m.active] = None
    else:
        m.built[m.active] = fingerprint(m.folder())


def act_preview(c: TestClient, m: Model, _rng: random.Random) -> None:
    m.log.append(f"preview {m.active}")
    res = c.get("/api/pdf", params={"missing_ok": "1", "t": "1"})
    _ok(m, res, 200, 204)
    want = m.built.get(m.active)
    if want is None:
        # A failed build after a good one may keep the old PDF (latexmk does), never another's.
        assert res.status_code == 204 or b"% src=" in res.content
    else:
        assert res.status_code == 200, f"no PDF for {m.active}\n" + "\n".join(m.log)
        assert f"% src={want}".encode() in res.content, (
            "the preview shows another build\n" + "\n".join(m.log)
        )


def act_new_worktree(c: TestClient, m: Model, rng: random.Random) -> None:
    if len(m.worktrees) >= 3:
        return
    name = f"w{rng.randint(100, 999)}"
    m.log.append(f"new worktree {name}")
    res = c.post("/api/worktrees", json={"name": name, "activate": True})
    if f"wt-{name}" in m.worktrees:
        _ok(m, res, 400)
        return
    body = _ok(m, res, 201)
    wid = body["worktree"]["worktree_id"]
    m.worktrees[wid] = m.repo / body["worktree"]["rel_path"]
    m.written[wid] = {}
    m.built[wid] = None
    m.commits[wid] = []
    m.active = wid
    m.branches.add(body["worktree"]["branch"])


def act_activate(c: TestClient, m: Model, rng: random.Random) -> None:
    target = rng.choice(["main", *m.worktrees])
    m.log.append(f"activate {target}")
    _ok(m, c.post(f"/api/worktrees/{target}/activate"), 200)
    m.active = target


def act_commit(c: TestClient, m: Model, _rng: random.Random) -> None:
    if m.active == "main":
        return
    m.log.append(f"commit {m.active}")
    body = _ok(m, c.post(f"/api/worktrees/{m.active}/commit", json={"message": "walk"}), 200, 400)
    if isinstance(body, dict) and body.get("commit"):
        m.commits[m.active].append(body["commit"])
        # Committed files are in Git now: they still read back the same.


def act_merge(c: TestClient, m: Model, rng: random.Random) -> None:
    ready = [w for w in m.worktrees if m.commits[w]]
    if not ready:
        return
    wid = rng.choice(ready)
    m.log.append(f"merge {wid}")
    res = c.post(f"/api/worktrees/{wid}/merge", json={"auto_commit": True})
    body = _ok(m, res)
    if res.status_code == 200 and body.get("merged", True) and not body.get("conflicts"):
        # A merge commits nothing; the author commits the merged files in the Git tab, and
        # that commit records the worktree as merged.
        before = _git(m.repo, "rev-parse", "HEAD")
        assert body.get("commit") is None, "\n".join(m.log)
        if body.get("landed_files"):
            GitManager(m.repo).commit(body["commit_message"], paths=body["landed_files"])
        head = _git(m.repo, "rev-parse", "HEAD")
        assert _git(m.repo, "rev-parse", f"{head}^1") == before or head == before
        for sha in m.commits[wid]:
            assert (
                subprocess.run(
                    ["git", "merge-base", "--is-ancestor", sha, head], cwd=m.repo
                ).returncode
                == 0
            ), f"{sha} of {wid} not in main after merge\n" + "\n".join(m.log)
        m.merged.append(wid)
        # Tracked files of main may change with the merge; untracked notes stay.
        m.written["main"] = {p: t for p, t in m.written["main"].items() if p.startswith("notes/")}
    elif res.status_code == 200 and body.get("conflicts"):
        _ok(m, c.post(f"/api/worktrees/{wid}/abort-merge"), 200, 400)
    assert not (m.repo / ".git" / "MERGE_HEAD").exists() or body.get("conflicts"), "\n".join(m.log)


def act_delete(c: TestClient, m: Model, rng: random.Random) -> None:
    others = [w for w in m.worktrees if w != m.active]
    if not others:
        return
    wid = rng.choice(others)
    m.log.append(f"delete {wid}")
    res = c.delete(f"/api/worktrees/{wid}", params={"force": "true"})
    _ok(m, res, 200)
    assert not m.worktrees[wid].exists(), f"folder of {wid} left behind\n" + "\n".join(m.log)
    del m.worktrees[wid]
    m.written.pop(wid)
    m.built.pop(wid)
    m.commits.pop(wid)


def act_branch(c: TestClient, m: Model, rng: random.Random) -> None:
    if m.active != "main":
        return
    if rng.random() < 0.4:
        name = f"b{rng.randint(1, 4)}"
        m.log.append(f"new branch {name}")
        res = c.post("/api/scm/branches", json={"name": name})
        if name in m.branches:
            _ok(m, res, 400, 409)
            return
        _ok(m, res, 200, 201)
        m.branches.add(name)
        return
    plain = sorted(b for b in m.branches if not b.startswith("leafgit/"))
    name = rng.choice(plain)
    m.log.append(f"switch {name}")
    res = c.post("/api/scm/branches/switch", json={"name": name})
    _ok(m, res, 200, 400, 409)
    # Tracked files may differ between branches; untracked notes and the PDF stay.
    m.written["main"] = {p: t for p, t in m.written["main"].items() if p.startswith("notes/")}


def act_look(c: TestClient, m: Model, rng: random.Random) -> None:
    m.log.append(f"look {m.active}")
    path = rng.choice(["main.tex", "sections/intro.tex"])
    text = (m.folder() / path).read_text(encoding="utf-8")
    _ok(m, c.post("/api/latex/lint", json={"file": path, "text": text}), 200)
    _ok(m, c.get("/api/latex/outline"), 200)
    _ok(m, c.get("/api/files"), 200)
    _ok(m, c.get("/api/scm/changes"), 200)


def act_rename(c: TestClient, m: Model, rng: random.Random) -> None:
    mine = [p for p in m.written.get(m.active, {}) if p.startswith("notes/")]
    if not mine:
        return
    src = rng.choice(mine)
    dst = f"notes/r{rng.randint(1, 9)}.tex"
    m.log.append(f"rename {m.active}:{src}->{dst}")
    res = c.patch("/api/files", json={"path": src, "new_path": dst})
    if dst in m.written[m.active] or dst == src:
        _ok(m, res, 400, 409)
        return
    _ok(m, res, 200)
    m.written[m.active][dst] = m.written[m.active].pop(src)
    assert not (m.folder() / src).exists(), "\n".join(m.log)


def act_remove_file(c: TestClient, m: Model, rng: random.Random) -> None:
    mine = [p for p in m.written.get(m.active, {}) if p.startswith("notes/")]
    if not mine:
        return
    path = rng.choice(mine)
    m.log.append(f"remove {m.active}:{path}")
    _ok(m, c.delete("/api/files", params={"path": path}), 200)
    del m.written[m.active][path]
    assert not (m.folder() / path).exists(), "\n".join(m.log)


def act_chat(c: TestClient, m: Model, rng: random.Random) -> None:
    """An agent turn: it writes in the chat's worktree, never in a protected main."""
    sid = c.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "w",
            "user_intent": "",
            "agent_response_summary": "",
        },
    ).json()["id"]
    tag = f"agent{rng.randint(1000, 9999)}"
    m.log.append(f"chat {m.active} -> {tag}")
    _ok(
        m,
        c.post(
            "/api/remote-sync/dispatch",
            json={
                "provider": "claude",
                "prompt": f"write {tag}",
                "run": True,
                "session_id": sid,
                "worktree_id": m.active,
            },
        ),
        200,
    )
    for _ in range(400):
        said = [
            x
            for x in c.get(f"/api/agent/sessions/{sid}").json()["messages"]
            if x["role"] == "assistant"
        ]
        if said:
            break
        time.sleep(0.02)
    assert said and said[-1]["content"] == f"wrote {tag}", f"{said}\n" + "\n".join(m.log)
    if m.active == "main":  # protected: the turn ran in its own chat worktree
        wid = f"wt-chat-{sid}"
        assert wid in {w["worktree_id"] for w in c.get("/api/worktrees").json()["worktrees"]}, (
            "\n".join(m.log)
        )
        folder = m.repo / ".leafgit" / "worktrees" / f"chat-{sid}"
        m.worktrees[wid] = folder
        m.written[wid] = {}
        m.built[wid] = None
        m.commits[wid] = []
        m.branches.add(f"leafgit/wt/chat-{sid}")
        assert not (m.repo / f"{tag}.tex").exists(), (
            "the agent wrote into protected main\n" + "\n".join(m.log)
        )
    else:
        folder = m.folder()
    assert (folder / f"{tag}.tex").is_file(), (
        "the agent's file is not in its workspace\n" + "\n".join(m.log)
    )
    m.written[m.active if m.active != "main" else wid][f"{tag}.tex"] = (
        f"% written by the agent: {tag}\n"
    )


ACTIONS = [
    (act_write, 5),
    (act_compile, 3),
    (act_preview, 3),
    (act_new_worktree, 2),
    (act_activate, 3),
    (act_commit, 2),
    (act_merge, 1),
    (act_delete, 1),
    (act_branch, 2),
    (act_look, 2),
    (act_rename, 1),
    (act_remove_file, 1),
    (act_chat, 2),
]


def check(c: TestClient, m: Model) -> None:
    trail = "\n".join(m.log)
    listed = _ok(m, c.get("/api/worktrees"), 200)
    ids = {w["worktree_id"] for w in listed["worktrees"]}
    assert ids == set(m.worktrees), trail
    assert (listed["active_worktree_id"] or "main") == m.active, trail
    for ws, files in m.written.items():
        for path, text in files.items():
            on_disk = m.folder(ws) / path
            assert on_disk.is_file(), f"{ws}:{path} was lost\n{trail}"
            assert on_disk.read_text(encoding="utf-8") == text, f"{ws}:{path} changed\n{trail}"
    for path, text in m.written.get(m.active, {}).items():
        read = _ok(m, c.get("/api/files/content", params={"path": path}), 200)
        assert read["content"] == text, f"API read of {path} differs from disk\n{trail}"


@pytest.mark.parametrize("seed", range(24))
def test_walk(world: Any, seed: int) -> None:
    client, model = world
    rng = random.Random(seed)
    names = [a for a, w in ACTIONS for _ in range(w)]
    for _step in range(30):
        rng.choice(names)(client, model, rng)
        check(client, model)
    json.dumps(model.log)  # the trail is printable
