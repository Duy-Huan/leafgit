"""Auto-Fix guardrails: no invented results, no unanchored edits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from leafgit.mcp_server import create_review_scoped_edit, update_review_item
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.revision_guard import (
    AutoFixBlocked,
    autofix_state,
    check_autofix,
    log_signature,
    span_resolves,
)
from tests.reviews import triage

REVIEW = "r1.md"
ITEMS = (
    "1. Please add an ablation experiment against a stronger baseline.\n"
    "2. Fix the phrasing of the introduction sentence.\n"
    "3. Clarify why this assumption holds?\n"
)


@pytest.fixture
def paper(tmp_path: Path, monkeypatch: Any) -> Path:
    repo = tmp_path / "paper"
    (repo / "sections").mkdir(parents=True)
    (repo / "main.tex").write_text(
        "\\section{Introduction}\n\\label{sec:intro}\nDraft claim.\n", encoding="utf-8"
    )
    monkeypatch.setenv("LEAFGIT_CONFIG_DIR", str(tmp_path / "cfg"))
    registry = ProjectRegistry(config_dir=tmp_path / "cfg")
    registry.add_project(name="p", local_path=repo, overleaf_id="ol")
    registry.set_active("p")
    manager = ReviewsManager(repo)
    manager.save_review(REVIEW, ITEMS)
    manager.parse_review_markdown(REVIEW)
    triage(manager, REVIEW, "experiment", "text", "rebuttal")
    return repo


def _row(repo: Path, item: str) -> dict[str, str]:
    return next(r for r in ReviewsManager(repo).get_matrix(REVIEW) if r["item_id"] == item)


def _add_log(repo: Path, name: str, text: str = "acc,0.9\n") -> None:
    logs = repo / ".paper_materials" / "02_experimental_logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "span",
    [
        "main.tex:3",
        "main.tex:L1-L3",
        "main.tex:1\u20132",
        "\\section{Introduction}",
        "\\label{sec:intro}",
        "main.tex:L3 \\section{Introduction}",
    ],
)
def test_spans_that_exist(paper: Path, span: str) -> None:
    assert span_resolves(paper, span)


@pytest.mark.parametrize(
    "span",
    [
        "",
        "TBD",
        "tbd",
        "main.tex",
        "the introduction",
        "\\section",
        "\\section{Missing}",
        "main.tex:0",
        "main.tex:L3-L2",
        "main.tex:L9",
        "other.tex:1",
        "../paper/../../x.tex:1",
        "main.tex:L3, other.tex:1",
    ],
)
def test_spans_that_do_not(paper: Path, span: str) -> None:
    assert not span_resolves(paper, span)


def test_hidden_folders_are_not_searched_for_sections(paper: Path) -> None:
    (paper / ".cache").mkdir()
    (paper / ".cache" / "old.tex").write_text("\\section{Ghost}\n", encoding="utf-8")
    assert not span_resolves(paper, "\\section{Ghost}")


def test_needs_exp_waits_for_a_new_log(paper: Path) -> None:
    _add_log(paper, ".hidden")
    _add_log(paper, "empty.csv", "")
    assert log_signature(paper) == []
    row = _row(paper, "R1-C1")
    state = autofix_state(paper, row)
    assert state["label"] == "Awaiting Logs" and state["code"] == "needs_experiment"
    assert "02_experimental_logs" in state["reason"]

    _add_log(paper, "ablation.csv")
    row = _row(paper, "R1-C1")
    assert row["status"] == "pending"
    assert "ablation.csv" in row["experiment_evidence"]
    assert autofix_state(paper, row)["code"] == "target_unresolved"
    ReviewsManager(paper).update_item(REVIEW, "R1-C1", target_location="main.tex:3")
    assert autofix_state(paper, _row(paper, "R1-C1"))["allowed"]


def test_logs_that_were_already_there_do_not_unlock(paper: Path) -> None:
    _add_log(paper, "old.csv")
    manager = ReviewsManager(paper)
    manager.save_review("r2.md", ITEMS)
    manager.parse_review_markdown("r2.md")
    triage(manager, "r2.md", "experiment", "text", "rebuttal")
    assert manager.get_matrix("r2.md")[0]["status"] == "needs_experiment"
    manager.parse_review_markdown("r2.md")  # reading again changes nothing that is known
    assert manager.get_matrix("r2.md")[0]["status"] == "needs_experiment"


def test_setting_the_status_back_does_not_bypass_the_gate(paper: Path) -> None:
    update_review_item(REVIEW, "R1-C1", status="pending", target_location="main.tex:3")
    with pytest.raises(AutoFixBlocked, match="needs_experiment"):
        check_autofix(paper, _row(paper, "R1-C1"))


def test_an_item_flagged_by_an_agent_waits_for_a_log_too(paper: Path) -> None:
    update_review_item(REVIEW, "R1-C2", status="needs_experiment", target_location="main.tex:3")
    assert not autofix_state(paper, _row(paper, "R1-C2"))["allowed"]
    update_review_item(REVIEW, "R1-C2", status="pending")
    assert not autofix_state(paper, _row(paper, "R1-C2"))["allowed"]
    ReviewsManager(paper).update_item(REVIEW, "R1-C2", action_type="experiment_needed")
    ReviewsManager(paper).approve(REVIEW)
    _add_log(paper, "new.csv")
    assert autofix_state(paper, _row(paper, "R1-C2"))["allowed"]


def test_matrix_from_an_older_version_gets_a_baseline(paper: Path) -> None:
    path = paper / ".paper_materials" / "reviews" / "r1_matrix.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["rows"][0]["experiment_baseline"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _row(paper, "R1-C1")["status"] == "needs_experiment"
    _add_log(paper, "late.csv")
    assert _row(paper, "R1-C1")["status"] == "pending"


def test_rebuttal_only_and_closed_items_are_refused(paper: Path) -> None:
    assert autofix_state(paper, _row(paper, "R1-C3"))["code"] == "rebuttal_only"
    update_review_item(REVIEW, "R1-C2", status="resolved", target_location="main.tex:3")
    assert autofix_state(paper, _row(paper, "R1-C2"))["code"] == "not_actionable"


def test_scoped_edit_tool_applies_the_same_gate(paper: Path) -> None:
    with pytest.raises(AutoFixBlocked) as blocked:
        create_review_scoped_edit(REVIEW, "R1-C1", "main.tex", 3, 3, "add numbers")
    assert blocked.value.to_dict()["code"] == "needs_experiment"
    with pytest.raises(AutoFixBlocked, match="target_unresolved"):
        create_review_scoped_edit(REVIEW, "R1-C2", "main.tex", 40, 41, "rephrase")
    with pytest.raises(KeyError):
        create_review_scoped_edit(REVIEW, "R1-C9", "main.tex", 3, 3, "x")
    assert create_review_scoped_edit(REVIEW, "R1-C2", "main.tex", 3, 3, "rephrase")["task"]


def test_a_matrix_whose_rows_are_not_a_list_reads_as_empty(paper: Path) -> None:
    path = paper / ".paper_materials" / "reviews" / "r1_matrix.json"
    path.write_text(json.dumps({"rows": "broken"}), encoding="utf-8")
    assert ReviewsManager(paper).get_matrix(REVIEW) == []


def test_web_routes(paper: Path, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from leafgit.web.app import create_app

    client = TestClient(create_app(config_dir=tmp_path / "cfg"))
    rows = client.get(f"/api/reviews/{REVIEW}/matrix").json()["rows"]
    assert rows[0]["autofix"]["label"] == "Awaiting Logs"
    assert rows[1]["autofix"]["code"] == "target_unresolved"

    first = client.post(f"/api/reviews/{REVIEW}/auto-fix", json={"item_id": "R1-C1"})
    assert first.status_code == 409
    assert first.json()["detail"]["code"] == "needs_experiment"
    everything = client.post(f"/api/reviews/{REVIEW}/auto-fix", json={})
    assert everything.status_code == 409
    assert {b["code"] for b in everything.json()["detail"]["blocked"]} == {
        "needs_experiment",
        "target_unresolved",
        "rebuttal_only",
    }

    item = f"/api/reviews/{REVIEW}/items/R1-C2"
    assert client.patch(item, json={"target_location": "TBD"}).status_code == 400
    assert client.patch(item, json={"target_location": "main.tex:L3"}).status_code == 200
    mixed = client.post(f"/api/reviews/{REVIEW}/auto-fix", json={}).json()
    assert mixed["count"] == 1 and len(mixed["blocked"]) == 2

    suggested = client.get("/api/skills/suggest", params={"worktree": "wt-outline"}).json()
    assert suggested["stage"] == "materials"
    assert suggested["skills"] == ["orchestra_outline_graph"]
    assert client.get("/api/skills/suggest").json()["skills"] == ["orchestra_material_gate"]
    (paper / "chapters").mkdir()  # a thesis
    thesis = client.get("/api/skills/suggest").json()["skills"]
    assert thesis == ["thesis-chapter-orchestrator", "orchestra_material_gate"]

    up = client.post(
        "/api/materials/upload",
        params={"kind": "experiment"},
        files={"file": ("ablation.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert up.status_code == 200
    rows = client.get(f"/api/reviews/{REVIEW}/matrix").json()["rows"]
    assert rows[0]["status"] == "pending"
