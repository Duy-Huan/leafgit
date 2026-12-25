"""Every HTTP route with odd input: the answer may be a refusal, never a crash (HTTP 500).

The input comes from the API's own schema (fixed seeds): values that exist, odd names, wrong
types, huge numbers. Nothing leaves the test folder: no tool but Git and no network.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import socket
import traceback
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit.git_ops import GitManager
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree

TOOLS = ("git", "sh", "cat", "env", "true", "false", "sleep", "uname")
ROUNDS = int(os.environ.get("FUZZ_ROUNDS", "1"))
STATE = (".leafgit", ".paper_materials", ".agents")
# Streams that do not end, and pages that are not JSON.
SKIPPED = {"/api/events", "/vendor/{asset_path}"}
ODD = [
    "",
    " ",
    ".",
    "..",
    "../../x",
    "a/b",
    "kết quả.tex",
    "ke\u0302\u0301t.tex",
    'it\'s "x" <b>&amp;',
    "100%",
    "#1",
    "-x",
    "--help",
    "a\nb",
    "a\x00b",
    "\\begin{x}",
    "[a-",
    "(",
    "x" * 300,
    "x/" * 200,
    "0",
    "-1",
    "None",
    "\ufeff",
    "😀",
]
KNOWN = [
    "main",
    "main.tex",
    "refs.bib",
    "sections",
    "sections/kết quả.tex",
    "skills/tone.md",
    "tone",
    "paper",
    "wt-draft",
    "smith2025",
    "claude",
    "ollama",
    "github",
    "overleaf",
    "notebooklm",
    "HEAD",
    "ours",
    "R1.md",
    "1",
    "REV-001",
]
WRONG: list[Any] = [None, True, -1, 0, 10**30, 1.5, "x", [], {}, [None], {"a": None}, [[]], [{}]]


class Fuzzer:
    def __init__(self, spec: dict[str, Any], rng: random.Random) -> None:
        self.parts, self.rng = spec["components"]["schemas"], rng

    def text(self) -> str:
        return self.rng.choice(KNOWN if self.rng.random() < 0.6 else ODD)

    def value(self, schema: dict[str, Any], depth: int = 0) -> Any:
        rng = self.rng
        if "$ref" in schema:
            return self.value(self.parts[schema["$ref"].rsplit("/", 1)[1]], depth)
        if rng.random() < 0.04:
            return rng.choice(WRONG)
        for many in ("anyOf", "oneOf", "allOf"):
            if many in schema:
                return self.value(rng.choice(schema[many]), depth)
        if "enum" in schema:
            return rng.choice(schema["enum"])
        kind = schema.get("type")
        if kind == "object" and "properties" in schema:
            need = schema.get("required", [])
            return {
                k: self.value(v, depth + 1)
                for k, v in schema["properties"].items()
                if (k in need and rng.random() < 0.97) or rng.random() < 0.4
            }
        if kind == "array":
            return [self.value(schema.get("items", {}), depth + 1) for _ in range(rng.randrange(3))]
        if kind == "string":
            return self.text()
        if kind in ("integer", "number"):
            return rng.choice([0, 1, 2, -1, 10**6, 10**30])
        if kind == "boolean":
            return rng.random() < 0.5
        if kind == "null":
            return None
        if depth < 3 and rng.random() < 0.5:  # an open object
            return {self.text(): self.value({}, depth + 1) for _ in range(rng.randrange(3))}
        return rng.choice([*WRONG, self.text(), [0], {"take": "ours"}, "all"])


@pytest.fixture
def api(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    tools, home = tmp_path / "bin", tmp_path / "home"
    tools.mkdir()
    home.mkdir()
    for name in TOOLS:
        (tools / name).symlink_to(shutil.which(name) or "/bin/false")
    for name, value in {
        "PATH": str(tools),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local"),
        "LEAFGIT_APP_DIR": str(home / "app"),
        "GIT_ALLOW_PROTOCOL": "file",
    }.items():
        monkeypatch.setenv(name, value)
    connect = socket.socket.connect

    def local_only(self: socket.socket, address: Any) -> None:
        if self.family != socket.AF_UNIX:
            raise ConnectionRefusedError(111, "no network in this test")
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    for rel, text in {
        "sections/kết quả.tex": "\\section{A}\nText~\\cite{smith2025}.\n",
        "skills/tone.md": "---\ndescription: d\n---\n# Tone\n",
    }.items():
        (sample_git_repo / rel).parent.mkdir(exist_ok=True)
        (sample_git_repo / rel).write_text(text, encoding="utf-8")
    GitManager(sample_git_repo).commit("start")
    ProjectRegistry(config_dir).add_project("paper", sample_git_repo, "")
    create_worktree(sample_git_repo, name="draft", activate=False)
    return TestClient(create_app(config_dir=config_dir), raise_server_exceptions=True)


def crashes(
    api: TestClient, config_dir: Path, rng: random.Random, methods: str = "", before: Any = None
) -> dict[str, str]:
    """Call every route (only `methods`, if given) with odd input; what crashed, and how."""
    app: Any = api.app
    spec = app.openapi()
    fuzz = Fuzzer(spec, rng)
    calls = [
        (path, method, operation)
        for path, found in spec["paths"].items()
        for method, operation in found.items()
        if path not in SKIPPED and method in (methods or method)
    ]
    crashed: dict[str, str] = {}
    registry = (config_dir / "projects.yaml").read_bytes()
    rng.shuffle(calls)
    for path, method, operation in calls:
        note = before() if before else ""
        url, query = path, {}
        for param in operation.get("parameters", []):
            if param["in"] == "path":
                text = str(fuzz.text()).replace("/", "%2F") or "x"
                url = url.replace(f"{{{param['name']}}}", re.sub(r"[?#\s\x00]", "_", text))
            elif param["in"] == "query" and (param.get("required") or rng.random() < 0.5):
                query[param["name"]] = fuzz.value(param["schema"])
        args: dict[str, Any] = {"params": query}
        content = operation.get("requestBody", {}).get("content", {})
        if "application/json" in content:
            args["json"] = fuzz.value(content["application/json"]["schema"])
        elif content:
            name = rng.choice([*ODD[4:9], "a.md", "a.zip", "a.tex"])
            args["files"] = {"file": (name, rng.choice([b"", b"x", b"PK\x03\x04", b"\xff"]))}
        try:
            status = api.request(method, url, **args).status_code
        except Exception:
            status = 500
            crashed[f"{method} {path}"] = f"{note} {args}\n{traceback.format_exc()[-1500:]}"
        if status == 500:
            crashed.setdefault(f"{method} {path}", f"{note} {url} {args}")
        if not before:
            (config_dir / "projects.yaml").write_bytes(registry)  # the paper stays registered
    return crashed


def report(crashed: dict[str, str]) -> str:
    return "\n\n".join(f"{k}: {v}" for k, v in sorted(crashed.items()))


@pytest.mark.parametrize("seed", range(2))
def test_no_input_crashes_a_route(api: TestClient, config_dir: Path, seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(ROUNDS):
        crashed = crashes(api, config_dir, rng)
        assert not crashed, report(crashed)


BROKEN = [b"", b"{", b"[]", b"null", b'{"a": 1}', b"\xff\xfe\x00", b"[1, null]", b"- a\n: b"]


@pytest.mark.parametrize("seed", range(ROUNDS))
def test_no_broken_state_file_crashes_a_page(
    api: TestClient, config_dir: Path, sample_git_repo: Path, seed: int
) -> None:
    """A state file that is empty, cut off or of another version: a refusal, or an empty list."""
    rng = random.Random(seed)
    crashes(api, config_dir, rng)  # leaves state of all kinds behind
    left: list[tuple[Path, bytes]] = []

    def break_one() -> str:
        while left:
            path, data = left.pop()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        files = [
            path
            for root in (config_dir, *(sample_git_repo / name for name in STATE))
            for path in sorted(root.rglob("*"))
            if path.suffix in (".json", ".yaml", ".jsonl", ".md") and path.is_file()
            if "worktrees" not in path.parts
        ]
        path = rng.choice(files)
        data = path.read_bytes()
        left.append((path, data))
        path.write_bytes(rng.choice([*BROKEN, data[: len(data) // 2]]))
        return f"{path.name}: {path.read_bytes()[:40]!r}"

    for _ in range(3):
        crashed = crashes(api, config_dir, rng, "get", break_one)
        assert not crashed, report(crashed)


@pytest.mark.parametrize("trouble", ["no git", "read-only", "disk full"])
def test_no_trouble_of_the_computer_crashes_a_route(
    api: TestClient,
    config_dir: Path,
    sample_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trouble: str,
) -> None:
    rng = random.Random(trouble)
    crashes(api, config_dir, rng)
    text = (sample_git_repo / "main.tex").read_bytes()
    folders = [p for p in (sample_git_repo, *sample_git_repo.rglob("*")) if p.is_dir()]
    if trouble == "no git":
        (tmp_path / "bin" / "git").unlink()
    elif trouble == "read-only":
        for folder in folders:
            folder.chmod(0o555)
    else:

        def full(*_args: object, **_more: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("leafgit.fsutil.os.replace", full)
    try:
        crashed = crashes(api, config_dir, rng, before=lambda: trouble)
    finally:
        for folder in folders:
            if folder.is_dir():
                folder.chmod(0o755)
    assert not crashed, report(crashed)
    assert trouble == "no git" or (sample_git_repo / "main.tex").read_bytes() == text
