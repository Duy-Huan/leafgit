"""Skill auto: which skills a request gets in which paper, and how they reach the agent."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leafgit import agent_runner, mcp_server
from leafgit.agent_stream import load_ai_settings, save_ai_settings
from leafgit.cli import app as cli_app
from leafgit.registry import ProjectRegistry
from leafgit.skill_auto import RULES, paper_status, pick
from leafgit.skills_manager import SkillsManager, core_skill
from leafgit.web.app import create_app

THESIS = "thesis-chapter-orchestrator"


def ids(manager: SkillsManager, prompt: str, kind: str = "paper", **kw: Any) -> list[str]:
    status = {"kind": kind, "stage": "writing", "reviews": kw.pop("reviews", False)}
    return [p["id"] for p in pick(manager, prompt, status, **kw)]


@pytest.fixture
def manager(tmp_path: Path) -> SkillsManager:
    return SkillsManager(tmp_path)


def test_every_rule_names_core_skills() -> None:
    for rule in RULES:
        assert rule.paper or rule.thesis
        for name in (*rule.paper, *rule.thesis, *rule.reads):
            assert core_skill(name) is not None, name


@pytest.mark.parametrize(
    ("prompt", "paper", "thesis"),
    [
        ("viết phần related work", "ieee-literature-synthesis", "thesis-lit-review-matrix"),
        ("viet lai phan mo dau cho hay", "ieee-academic-style", "thesis-intro-and-conclusion"),
        ("vẽ sơ đồ kiến trúc", "ieee-tikz-design-system", "ieee-tikz-design-system"),
        ("sửa lỗi Overfull ở trang 3", "ieee-latex-typesetting-qa", "thesis-typesetting-layout"),
        ("rút gọn abstract còn 180 từ", "ieee-abstract-craft", "thesis-intro-and-conclusion"),
        ("làm lại bảng 2 cho gọn", "ieee-table-architecture", "ieee-table-architecture"),
        ("trả lời reviewer 2", "leafgit_revise", "leafgit_revise"),
        ("review this draft", "self-review-orchestrator", "thesis-coherence-audit"),
        ("ký hiệu x bị trùng", "ieee-math-notation", "thesis-global-state-sync"),
        ("edit sections/related_work.tex", "ieee-literature-synthesis", "thesis-lit-review-matrix"),
        ("viết cả bài báo từ logs", "leafgit-paper-workflow", THESIS),
    ],
)
def test_the_request_and_the_kind_of_paper_decide(
    manager: SkillsManager, prompt: str, paper: str, thesis: str
) -> None:
    assert ids(manager, prompt)[0] == paper
    assert ids(manager, prompt, "thesis")[0] == thesis


@pytest.mark.parametrize(
    "prompt",
    [
        "cảm ơn",
        "/compact",
        "/my-own-skill draw a diagram",
        "mô hình này tốt bằng bao nhiêu phần trăm?",
        "why does Table 2 show a drop?",
        "/leafgit-ask vẽ sơ đồ này thế nào",
        "tóm tắt giúp tôi bài này nói gì",
        "push lên overleaf",
        "xem ```\\begin{table} related work``` này",
        "xem @.paper_materials/chat_attachments/ab_diagram.png",
    ],
)
def test_small_talk_commands_and_questions_get_none(manager: SkillsManager, prompt: str) -> None:
    assert ids(manager, prompt) == [] == ids(manager, prompt, "thesis")


def test_a_question_gets_only_what_helps_to_read(manager: SkillsManager) -> None:
    asked = "what do the cited papers say about related work on depth?"
    want = ["notebooklm-query-protocol", "notebooklm-claim-verifier"]
    assert ids(manager, asked) == want == ids(manager, asked, "thesis")


def test_every_subject_gets_a_place_and_no_word_counts_twice(manager: SkillsManager) -> None:
    both = ids(manager, "kiểm tra trích dẫn trong phần related work")
    assert both[:2] == ["ieee-literature-synthesis", "notebooklm-claim-verifier"] and len(both) == 3
    assert ids(manager, "đóng vai reviewer đánh giá bài") == ["self-review-orchestrator"]


def test_a_long_pasted_passage_is_not_the_request(manager: SkillsManager) -> None:
    pasted = "x " * 400 + "draw a diagram " + "x " * 400
    assert ids(manager, f"polish this: {pasted}") == ["ieee-academic-style"]


def test_state_of_the_paper(manager: SkillsManager) -> None:
    assert ids(manager, "sửa theo góp ý của thầy") == []
    assert ids(manager, "sửa theo góp ý của thầy", reviews=True) == ["leafgit_revise"]
    assert ids(manager, "tiếp tục đi") == ["orchestra_section_dispatch", "ieee-academic-style"]
    assert ids(manager, "tiếp tục đi", "thesis")[0] == THESIS
    assert "acm_sigconf" in ids(manager, "viết phần related work", "acm")
    assert THESIS in ids(manager, "viết phần related work", "thesis")


def test_the_authors_choice_comes_first(manager: SkillsManager) -> None:
    draw = "vẽ sơ đồ"
    assert len(ids(manager, draw)) == 3
    assert "ieee-tikz-design-system" not in ids(manager, draw, attached=["ieee-tikz-design-system"])
    assert ids(manager, draw, attached=["a", "b", "c", "d"]) == []
    assert len(ids(manager, draw, local=True)) == 2
    assert ids(manager, "xử lý cái này", review_attached=True) == ["leafgit_revise"]


def test_the_papers_own_skills_are_found_by_name(tmp_path: Path) -> None:
    for name in ("icml-notation", "ab"):
        SkillsManager(tmp_path).save_skill(name, "# X")
    own = SkillsManager(tmp_path)
    assert ids(own, "dùng ICML notation cho đoạn này")[0] == "icml-notation"
    assert ids(own, "ab") == []


def test_paper_status(tmp_path: Path) -> None:
    assert paper_status(tmp_path) == {"kind": "paper", "stage": "materials", "reviews": False}
    main = tmp_path / "main.tex"
    main.write_text("% \\documentclass{book}\n\\documentclass[sigconf]{acmart}\n", "utf-8")
    assert paper_status(tmp_path)["kind"] == "acm"
    main.write_text("\\documentclass[a4paper, oneside]{book}\n", "utf-8")
    assert paper_status(tmp_path)["kind"] == "thesis"
    main.unlink()
    (tmp_path / "chapters").mkdir()
    reviews = tmp_path / ".paper_materials" / "reviews"
    reviews.mkdir(parents=True)
    (reviews / "r1.md").write_text("1. Why?", "utf-8")
    assert paper_status(tmp_path) == {"kind": "thesis", "stage": "materials", "reviews": True}


@pytest.fixture
def paper(config_dir: Path, sample_git_repo: Path) -> Path:
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    return sample_git_repo


def test_chat_gets_them_only_when_it_is_on(
    paper: Path, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []

    def fake_agent(_provider: str, _prompt: str, _cwd: Path, **kw: Any) -> str:
        told.append(kw.get("system_prompt", ""))
        return "done"

    monkeypatch.setattr(agent_runner, "run_agent", fake_agent)
    with TestClient(create_app(config_dir=config_dir)) as client:
        new = {"agent_name": "claude", "session_title": "A", "user_intent": ""}
        sid = client.post("/api/agent/sessions", json={**new, "agent_response_summary": ""}).json()[
            "id"
        ]
        body: dict[str, Any] = {
            "prompt": "draw a diagram of the system",
            "run": True,
            "session_id": sid,
            "skill_auto": True,
        }

        def send(**more: Any) -> list[str]:
            seen = len(told)
            answer = client.post("/api/remote-sync/dispatch", json={**body, **more})
            assert answer.status_code == 200, answer.text
            for _ in range(300):
                if len(told) > seen:
                    break
                time.sleep(0.02)
            return list(answer.json()["skills"])

        wish = {"prompt": body["prompt"]}
        assert send() == []
        assert client.post("/api/skills/auto", json=wish).json() == {"on": False, "skills": []}

        assert client.put("/api/settings/ai", json={"skill_auto": True}).json()["skill_auto"]
        shown = client.post("/api/skills/auto", json=wish).json()
        assert shown["on"] and "diagram" in shown["skills"][0]["reason"]
        assert send() == [s["id"] for s in shown["skills"]]
        assert "### Skill: ieee-tikz-design-system" in told[-1]
        assert "LeafGit chose ieee-tikz-design-system" in told[-1]
        assert send(skill_auto=False) == []  # a popup, a button: only the chat asks for it
        # The old name of a skill the author attached is the same skill.
        mine = send(skills=[{"id": "tikz_diagram"}])
        assert mine[0] == "ieee-tikz-design-system" and len(mine) == 3
        assert "LeafGit chose ieee-tikz-design-system" not in told[-1]

        seen = len(told)
        queued = client.post(
            f"/api/agent/sessions/{sid}/queue",
            json={"prompt": "draw a diagram", "skill_auto": True},
        )
        assert queued.status_code == 201 and queued.json()["item"]["skill_auto"] is True
        for _ in range(300):
            if len(told) > seen:
                break
            time.sleep(0.02)
        assert "### Skill: ieee-tikz-design-system" in told[-1]


def test_command_line_and_agent_tool(paper: Path, config_dir: Path) -> None:
    run = CliRunner().invoke
    assert "off" in run(cli_app, ["skills", "auto"]).output
    assert run(cli_app, ["skills", "auto", "maybe"]).exit_code == 1
    assert "on" in run(cli_app, ["skills", "auto", "on"]).output
    assert load_ai_settings(config_dir)["skill_auto"] is True
    save_ai_settings(config_dir, idle_timeout_seconds=900)
    assert load_ai_settings(config_dir)["skill_auto"] is True  # other settings leave it alone
    run(cli_app, ["skills", "auto", "off"])
    assert load_ai_settings(config_dir)["skill_auto"] is False

    shown = run(cli_app, ["skills", "pick", "polish the abstract"]).output
    assert "ieee-abstract-craft" in shown and "abstract" in shown
    assert "No skill needed" in run(cli_app, ["skills", "pick", "thanks"]).output
    text = run(cli_app, ["skills", "pick", "polish the abstract", "--text"]).output
    assert "### Skill: ieee-abstract-craft" in text

    fit = mcp_server.list_paper_skills(task="polish the abstract")
    assert fit["skills"][0]["id"] == "ieee-abstract-craft"
    assert len(mcp_server.list_paper_skills()["skills"]) >= 50
