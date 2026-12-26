"""Spec 1.29, features 2 and 3: skills, every provider x skill set x command x run/queue.

Each turn goes through the real `run_agent` against fake CLIs that record their argv, and
Ollama against a fake HTTP server that records the request, so the test sees exactly where
the skill text lands: in the instructions of the turn (spec 2.4), never in the author's text.
"""

from __future__ import annotations

import http.server
import itertools
import json
import os
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit.agent_runner import MAX_ARG_BYTES, AgentError, run_agent
from leafgit.agent_stream import save_ai_settings
from leafgit.registry import ProjectRegistry
from leafgit.skills_manager import (
    MAX_TURN_SKILLS,
    SKILL_ALIASES,
    STAGE_SUGGESTIONS,
    SkillsManager,
    core_skill,
    load_core_skills,
    suggest_skills,
)
from leafgit.web.app import create_app

ZIP = Path(__file__).parent / "fixtures" / "leafgit-core-skills.zip"
REPLY = "Skill turn answered."
CLIS = ("claude", "codex", "agy", "gemini")
PROVIDERS = ("claude", "codex", "agy", "antigravity", "gemini", "ollama")
CORE = sorted(load_core_skills())
# name -> (skills sent, ids the turn must carry, HTTP status)
SETS: dict[str, tuple[list[dict[str, str]], list[str], int]] = {
    "none": ([], [], 200),
    "core-once": ([{"id": "ieee-academic-style"}], ["ieee-academic-style"], 200),
    "core-pinned": (
        [{"id": "orchestra_review_rollback", "mode": "pinned"}],
        ["orchestra_review_rollback"],
        200,
    ),
    "alias-ieee_conference": ([{"id": "ieee_conference"}], ["ieee-academic-style"], 200),
    "alias-tikz_diagram": ([{"id": "tikz_diagram"}], ["ieee-tikz-design-system"], 200),
    "alias-notebooklm_research": (
        [{"id": "notebooklm_research"}],
        ["notebooklm-query-protocol"],
        200,
    ),
    "alias-with-md": ([{"id": "tikz_diagram.md"}], ["ieee-tikz-design-system"], 200),
    "repo-flat": ([{"id": "house-style"}], ["house-style"], 200),
    "repo-folder": ([{"id": "lab-figures", "mode": "pinned"}], ["lab-figures"], 200),
    "core+repo": (
        [{"id": "ieee-abstract-craft", "mode": "pinned"}, {"id": "house-style"}],
        ["ieee-abstract-craft", "house-style"],
        200,
    ),
    "same-twice": (
        [{"id": "tikz_diagram"}, {"id": "ieee-tikz-design-system", "mode": "pinned"}],
        ["ieee-tikz-design-system"],
        200,
    ),
    "two": (
        [{"id": "acm_sigconf"}, {"id": "thesis_monograph"}],
        ["acm_sigconf", "thesis_monograph"],
        200,
    ),
    "three": (
        [{"id": "acm_sigconf"}, {"id": "thesis_monograph"}, {"id": "leafgit_revise"}],
        ["acm_sigconf", "thesis_monograph", "leafgit_revise"],
        200,
    ),
    "max": ([{"id": n} for n in CORE[:MAX_TURN_SKILLS]], CORE[:MAX_TURN_SKILLS], 200),
    "over-max": ([{"id": n} for n in CORE[: MAX_TURN_SKILLS + 1]], [], 400),
    "unknown": ([{"id": "no-such-skill"}], [], 404),
    "unsafe": ([{"id": "../../etc/passwd"}], [], 400),
    "bad-mode": ([{"id": "acm_sigconf", "mode": "forever"}], [], 422),
}
PROMPTS = {
    "plain": ("polish the abstract", "agent", "polish the abstract"),
    "ask": ("/leafgit-ask what is the title?", "ask", "what is the title?"),
    "fix": ("/leafgit-fix tighten the intro", "agent", "tighten the intro"),
}

FAKE = """#!{python}
import json, os, sys
name = os.path.basename(sys.argv[0])
stdin = ""
if "--input-format" in sys.argv:  # a Claude chat turn gets its message on stdin
    stdin = json.loads(sys.stdin.readline())["message"]["content"]
with open(os.environ["SKILL_ARGV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"cli": name, "argv": sys.argv[1:], "stdin": stdin}}) + "\\n")
sys.stdout.write(open(os.path.join(os.environ["SKILL_OUT_DIR"], name), encoding="utf-8").read())
"""


def _jl(*objs: dict[str, Any]) -> str:
    return "".join(json.dumps(o) + "\n" for o in objs)


OUTPUT = {
    "claude": _jl(
        {"type": "system", "subtype": "init", "session_id": "s-1"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": REPLY}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": REPLY},
    ),
    "codex": _jl(
        {"type": "thread.started", "thread_id": "th-1"},
        {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": REPLY}},
        {"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 5}},
    ),
    "agy": _jl(
        {"event": "init", "conversation_id": "c-1"},
        {
            "event": "result",
            "result": {"conversation_id": "c-1", "status": "SUCCESS", "response": REPLY},
        },
    ),
    "gemini": _jl(
        {"type": "init", "session_id": "g-1"},
        {"type": "message", "role": "assistant", "content": REPLY, "delta": True},
        {"type": "result", "status": "success"},
    ),
}


class _FakeOllama(http.server.BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []

    def log_message(self, *_args: Any) -> None:
        return

    def _send(self, body: bytes, kind: str = "application/json") -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self._send(json.dumps({"models": [{"name": "tiny:1b", "size": 1}]}).encode())

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        if self.path == "/api/chat":
            type(self).seen.append(body)
            lines = [
                {"message": {"role": "assistant", "content": REPLY}, "done": False},
                {"done": True, "prompt_eval_count": 3, "eval_count": 3},
            ]
            self._send(
                "".join(json.dumps(x) + "\n" for x in lines).encode(), "application/x-ndjson"
            )
        else:
            self._send(b"{}")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("skills")
    bin_dir, out_dir = root / "bin", root / "out"
    bin_dir.mkdir()
    out_dir.mkdir()
    for name in CLIS:
        script = bin_dir / name
        script.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
        script.chmod(0o755)
        (out_dir / name).write_text(OUTPUT[name], encoding="utf-8")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    saved = {
        k: os.environ.get(k)
        for k in (
            "PATH",
            "SKILL_ARGV_LOG",
            "SKILL_OUT_DIR",
            "LEAFGIT_CONFIG_DIR",
            "LEAFGIT_AUTH_TOKEN",
        )
    }
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    os.environ["SKILL_ARGV_LOG"] = str(root / "argv.jsonl")
    os.environ["SKILL_OUT_DIR"] = str(out_dir)
    cfg = root / "cfg"
    os.environ["LEAFGIT_CONFIG_DIR"] = str(cfg)
    os.environ["LEAFGIT_AUTH_TOKEN"] = ""
    save_ai_settings(cfg, ollama_url=f"http://127.0.0.1:{server.server_address[1]}")
    repo = root / "paper"
    repo.mkdir()
    (repo / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    skills = repo / "skills"
    (skills / "figures" / "lab-figures").mkdir(parents=True)
    (skills / "house-style.md").write_text(
        "---\nname: house-style\ndescription: Our lab's style.\n---\nHOUSE_STYLE_MARKER\n",
        encoding="utf-8",
    )
    (skills / "figures" / "lab-figures" / "SKILL.md").write_text(
        "---\ndescription: Lab figures.\n---\nLAB_FIGURES_MARKER\n", encoding="utf-8"
    )
    registry = ProjectRegistry(config_dir=cfg)
    registry.add_project(name="paper", local_path=repo, overleaf_id="local_only")
    registry.set_active("paper")
    with TestClient(create_app(config_dir=cfg)) as client:
        yield {"client": client, "root": root, "cfg": cfg, "repo": repo, "n": itertools.count()}
    server.shutdown()
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _session(client: TestClient, provider: str) -> int:
    made = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": provider,
            "session_title": "skills",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    assert made.status_code == 201, made.text
    return int(made.json()["id"])


def _wait_reply(client: TestClient, sid: int) -> dict[str, Any]:
    for _ in range(400):
        shown = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        said = [m for m in shown if m["role"] == "assistant"]
        if said:
            return {"messages": shown, "reply": said[-1]}
        time.sleep(0.02)
    raise AssertionError("no reply")


def _whole_lines(path: Path) -> list[str]:
    """The finished lines of a log that the server may be writing to at this moment."""
    return [line for line in path.read_text(encoding="utf-8").split("\n")[:-1] if line]


def _events(cfg: Path, kind: str) -> list[dict[str, Any]]:
    path = cfg / "events.jsonl"
    if not path.is_file():
        return []
    rows = [json.loads(line) for line in _whole_lines(path)]
    return [r for r in rows if r.get("event_type") == kind]


def _argv_lines(root: Path) -> list[dict[str, Any]]:
    path = root / "argv.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in _whole_lines(path)]


def _instructions_and_text(
    provider: str, root: Path, before: int, n_ollama: int
) -> tuple[str, str]:
    """(what the turn was told as instructions, what it got as the message) for one turn."""
    if provider == "ollama":
        sent = _FakeOllama.seen[n_ollama]["messages"]
        assert sent[0]["role"] == "system"
        return sent[0]["content"], sent[-1]["content"]
    calls = _argv_lines(root)[before:]
    assert len(calls) == 1, calls
    argv = calls[0]["argv"]
    if provider == "claude":
        system = argv[argv.index("--append-system-prompt") + 1]
        return system, calls[0]["stdin"]
    # codex, agy, gemini: one argument with the instructions first, then the message.
    joined = max(argv, key=len)
    return joined, joined


CASES = [
    pytest.param(p, s, c, run, id=f"{p}|{s}|{c}|{'run' if run else 'queue'}")
    for p, s, c, run in itertools.product(PROVIDERS, SETS, PROMPTS, (True, False))
]


@pytest.mark.parametrize(("provider", "skill_set", "command", "run"), CASES)
def test_skills_reach_the_turn_as_instructions(
    world: dict[str, Any], provider: str, skill_set: str, command: str, run: bool
) -> None:
    client: TestClient = world["client"]
    sent, want_ids, want_status = SETS[skill_set]
    text, want_mode, user_words = PROMPTS[command]
    sid = _session(client, provider)
    argv_before = len(_argv_lines(world["root"]))
    ollama_before = len(_FakeOllama.seen)
    events_before = len(_events(world["cfg"], "skill_injected"))
    reply = client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": provider,
            "model_name": "tiny:1b" if provider == "ollama" else None,
            "prompt": text,
            "run": run,
            "session_id": sid,
            "skills": sent,
        },
    )
    assert reply.status_code == want_status, reply.text
    if want_status != 200:
        assert len(_argv_lines(world["root"])) == argv_before  # nothing started
        assert len(_events(world["cfg"], "skill_injected")) == events_before
        return
    body = reply.json()
    assert body["skills"] == want_ids
    local_heavy = provider == "ollama" and len(want_ids) > 2
    assert bool(body["warnings"]) is local_heavy
    if local_heavy:
        assert "local model" in body["warnings"][0]

    injected = _events(world["cfg"], "skill_injected")[events_before:]
    if want_ids:
        assert len(injected) == 1
        payload = injected[0]["payload"]
        assert payload["event"] == "skill_injected"
        assert payload["skills"] == want_ids
        assert set(payload["modes"]) == set(want_ids)
        pinned = {
            SKILL_ALIASES.get(s["id"].removesuffix(".md"), s["id"].removesuffix(".md"))
            for s in sent
            if s.get("mode") == "pinned"
        }
        for sid_ in want_ids:
            assert payload["modes"][sid_] == ("pinned" if sid_ in pinned else "once")
        assert payload["estimated_tokens"] > 0
    else:
        assert injected == []

    if not run:
        queued = body["queued"]["prompt"]
        for sid_ in want_ids:
            assert f"### Skill: {sid_}" in queued
        assert queued.endswith(text)
        return

    done = _wait_reply(client, sid)
    # The page stores the author's message itself; nothing the turn stores holds skill text.
    assert "### Skill:" not in json.dumps(done["messages"])
    total = sum(len(load_core_skills()[i].content) for i in want_ids if i in load_core_skills())
    if provider in ("codex", "agy", "antigravity", "gemini") and total > MAX_ARG_BYTES:
        assert done["reply"]["content"].startswith("⚠️") and "too long" in done["reply"]["content"]
        return
    assert done["reply"]["content"] == REPLY, done["reply"]["content"]
    instructions, message = _instructions_and_text(
        "agy" if provider == "antigravity" else provider, world["root"], argv_before, ollama_before
    )
    assert user_words in message
    for sid_ in want_ids:
        assert f"### Skill: {sid_}" in instructions
    if "house-style" in want_ids:
        assert "HOUSE_STYLE_MARKER" in instructions
    if "lab-figures" in want_ids:
        assert "LAB_FIGURES_MARKER" in instructions
    if provider in ("claude", "ollama"):
        # Kept apart from the author's message: a resumed chat does not pile up copies.
        assert "### Skill:" not in message
    elif want_ids:
        assert instructions.index("### Skill:") < instructions.rindex(user_words)
    if not want_ids:
        assert "### Skill:" not in instructions


@pytest.mark.parametrize("provider", ("claude", "ollama"))
@pytest.mark.parametrize("skill_id", CORE)
def test_every_core_skill_reaches_the_turn_with_its_whole_text(
    world: dict[str, Any], provider: str, skill_id: str
) -> None:
    """RA: each of the Core skills (not just a sample) is loaded and injected on its own."""
    client: TestClient = world["client"]
    sid = _session(client, provider)
    argv_before = len(_argv_lines(world["root"]))
    ollama_before = len(_FakeOllama.seen)
    reply = client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": provider,
            "model_name": "tiny:1b" if provider == "ollama" else None,
            "prompt": "use it",
            "run": True,
            "session_id": sid,
            "skills": [{"id": skill_id}],
        },
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["skills"] == [skill_id]
    assert _wait_reply(client, sid)["reply"]["content"] == REPLY
    instructions, message = _instructions_and_text(
        provider, world["root"], argv_before, ollama_before
    )
    assert load_core_skills()[skill_id].content.strip() in instructions
    assert "### Skill:" not in message


def test_a_pinned_skill_is_not_repeated_in_a_resumed_claude_chat(world: dict[str, Any]) -> None:
    client: TestClient = world["client"]
    sid = _session(client, "claude")
    for turn in range(3):
        before = len(_argv_lines(world["root"]))
        client.post(
            "/api/remote-sync/dispatch",
            json={
                "provider": "claude",
                "prompt": f"turn {turn}",
                "run": True,
                "session_id": sid,
                "skills": [{"id": "acm_sigconf", "mode": "pinned"}],
            },
        )
        for _ in range(400):
            if len(_argv_lines(world["root"])) > before:
                break
            time.sleep(0.02)
        time.sleep(0.1)
        message = _argv_lines(world["root"])[before]["stdin"]
        assert message.endswith(f"turn {turn}")
        assert "### Skill:" not in message


@pytest.mark.parametrize("provider", ("codex", "agy", "gemini"))
def test_instructions_and_message_must_fit_together(tmp_path: Path, provider: str) -> None:
    """Each part under the limit, the single argument they become over it (bug AI05)."""
    half = "x" * (MAX_ARG_BYTES // 2 + 1000)
    with pytest.raises(AgentError, match="too long") as caught:
        run_agent(provider, half, tmp_path, session_uid="u", mode="agent", system_prompt=half)
    assert "Errno" not in str(caught.value)


# ---- Feature 3: the zip, the index, the old names ------------------------------------------


def _zip_skills() -> dict[str, str]:
    found: dict[str, str] = {}
    with zipfile.ZipFile(ZIP) as archive:
        for name in archive.namelist():
            if name.endswith(".md"):
                found[name] = archive.read(name).decode("utf-8")
    return found


# The author had these rewritten in 1.35 (NotebookLM as a colleague). Every other text is theirs.
REWRITTEN = {
    "notebooklm-claim-verifier",
    "notebooklm-corpus-registry",
    "notebooklm-grounded-synthesis",
    "notebooklm-query-protocol",
    "leafgit-paper-workflow",
    "orchestra_plot_lit_sync",
}
# Merged into the group for revisions in 1.36, also with their word.
MERGED = {"ieee_rebuttal_and_revision_skill": "revision-response-letter"}


def test_every_file_of_the_zip_is_a_core_skill_with_its_text_unchanged() -> None:
    core = load_core_skills()
    texts = _zip_skills()
    assert len(texts) == 27
    seen: set[str] = set()
    for name, text in texts.items():
        if merged := MERGED.get(Path(name).stem):
            assert core_skill("ieee-rebuttal-revision") is core[merged]
            seen.add(merged)
            continue
        folder = name.split("/")[1]
        match = [s for s in core.values() if s.content.startswith(text.rstrip())]
        if not match and Path(name).stem in REWRITTEN:
            match = [core[Path(name).stem]]
        assert match, f"{name} is not a core skill"
        skill = match[0]
        assert skill.category == folder, (name, skill.category)
        seen.add(skill.id)
    assert len(seen) == 26  # ieee-data-visual-encoding is the same file as another one
    legacy = {
        "acm_sigconf",
        "thesis_monograph",
        "leafgit_remote",
        "scoped_inline_edit",
        "leafgit_revise",
    }
    self_review = {
        "self-review-orchestrator",
        "self-review-literature-novelty",
        "self-review-methodology-soundness",
        "self-review-clarity-and-framing",
        "self-review-verdict-and-action",
        "revision-reviewer-intent",
        "revision-closing-check",
        "revision-manuscript",
    }  # added after 1.29, not in the zip
    assert legacy <= set(core)
    thesis = {s.id for s in core.values() if s.category == "10-leafgit-thesis"}  # added in 1.38
    assert set(core) == seen | legacy | self_review | thesis


@pytest.mark.parametrize("skill_id", CORE)
def test_each_core_skill_is_listed_the_same_everywhere(
    world: dict[str, Any], skill_id: str
) -> None:
    from leafgit.mcp_server import list_paper_skills

    skill = load_core_skills()[skill_id]
    assert skill.description
    assert skill.path == f"{skill.category}/{skill.path.split('/')[1]}/SKILL.md"
    api = {s["id"]: s for s in world["client"].get("/api/skills").json()["skills"]}[skill_id]
    mcp = {s["id"]: s for s in list_paper_skills()["skills"]}[skill_id]
    for row in (api, mcp):
        assert row["scope"] == "core" and row["locked"] is True
        assert row["name"] == skill_id and row["category"] == skill.category
        assert row["path"] == skill.path and row["description"] == skill.description
    shown = world["client"].get(f"/api/skills/{skill_id}")
    assert shown.status_code == 200
    assert shown.json()["content"] == skill.content
    assert world["client"].put(f"/api/skills/{skill_id}", json={"content": "x"}).status_code in (
        403,
        405,
    )


@pytest.mark.parametrize(("old", "new"), sorted(SKILL_ALIASES.items()))
def test_old_names_still_open_the_new_skill(world: dict[str, Any], old: str, new: str) -> None:
    manager = SkillsManager(world["repo"])
    assert manager.find_skill(old).id == new
    assert manager.find_skill(f"{old}.md").id == new
    assert world["client"].get(f"/api/skills/{old}").status_code == 200


STAGES = [
    ("materials", "", ["orchestra_material_gate"]),
    ("outline", "", ["orchestra_outline_graph"]),
    ("plotting_and_lit", "", ["orchestra_plot_lit_sync", "notebooklm_research", "tikz_diagram"]),
    ("writing", "", ["orchestra_section_dispatch", "ieee-academic-style"]),
    ("refinement", "", ["orchestra_review_rollback", "leafgit_revise", "self-review-orchestrator"]),
    ("", "wt-outline", ["orchestra_outline_graph"]),
    (
        "materials",
        "plotting_and_lit",
        ["orchestra_plot_lit_sync", "notebooklm_research", "tikz_diagram"],
    ),
    (
        "writing",
        "wt-review-r2",
        ["orchestra_review_rollback", "leafgit_revise", "self-review-orchestrator"],
    ),
    ("", "", []),
    ("unknown-stage", "chat-1", []),
]


@pytest.mark.parametrize(("stage", "worktree", "want"), STAGES)
def test_stage_and_worktree_suggestions(stage: str, worktree: str, want: list[str]) -> None:
    got = suggest_skills(stage, worktree)
    assert got == want
    manager = SkillsManager(Path("."))
    for name in got:
        manager.find_skill(name)  # every suggestion can be attached
    assert set(STAGE_SUGGESTIONS) == {
        "materials",
        "outline",
        "plotting_and_lit",
        "writing",
        "refinement",
    }
