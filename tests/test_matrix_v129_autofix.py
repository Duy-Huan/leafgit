"""Spec 1.29, feature 1: every combination of item kind x status x logs x Target Span.

The expected verdict comes from an oracle written from the spec, not from the code, and
the four places that decide (the matrix row the page draws, the Auto-Fix route, the MCP
tool and the span field) must all agree with it.
"""

from __future__ import annotations

import itertools
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit.mcp_server import create_review_scoped_edit
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.web.app import create_app
from tests.reviews import triage

REVIEW = "r1.md"
COMMENTS = {
    "text": "Fix the phrasing of the introduction sentence.",
    "figure": "Improve the figure caption layout.",
    "rebuttal": "Clarify why this assumption holds?",
    "experiment": "Please add an ablation experiment against a stronger baseline.",
}
# (kind of comment, how the status is set afterwards)
SETUPS = {
    "text-pending": ("text", None),
    "text-in-progress": ("text", "in_progress"),
    "text-done": ("text", "done"),
    "figure-pending": ("figure", None),
    "rebuttal": ("rebuttal", None),
    "experiment-flagged": ("experiment", None),
    "experiment-reset-by-hand": ("experiment", "pending"),
    "text-flagged-by-hand": ("text", "needs_experiment"),
}
LOGS = (
    "none",
    "before-flag",
    "new-after-flag",
    "uploaded-after-flag",
    "empty-after-flag",
    "hidden-after-flag",
    "new-then-deleted",
    "new-seen-then-deleted",
)
SPANS = {
    "TBD": False,
    "tbd": False,
    " TbD ": False,
    "": False,
    "main.tex:L1-L3": True,
    "main.tex:2": True,
    "main.tex:L1-L99": False,
    "main.tex:L3-L1": False,
    "missing.tex:1": False,
    "../outside.tex:1": False,
    "\\section{Introduction}": True,
    "\\label{sec:intro}": True,
    "\\section{Nope}": False,
    "main.tex:L1 \\section{Nope}": False,
    "the introduction": False,
}
PAPER = "\\section{Introduction}\n\\label{sec:intro}\nDraft claim.\n"


def _expected(setup: str, logs: str, span: str) -> str:
    """The spec's rule, written out on its own."""
    kind, status = SETUPS[setup]
    experimental = kind == "experiment" or status == "needs_experiment"
    fresh_log = logs in ("new-after-flag", "uploaded-after-flag")
    if kind == "rebuttal":
        return "rebuttal_only"
    if experimental and not fresh_log:
        return "needs_experiment"
    if status == "done":
        return "not_actionable"
    if not SPANS[span]:
        return "target_unresolved"
    return "ok"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("autofix")
    cfg = root / "cfg"
    old = os.environ.get("LEAFGIT_CONFIG_DIR")
    os.environ["LEAFGIT_CONFIG_DIR"] = str(cfg)
    registry = ProjectRegistry(config_dir=cfg)
    with TestClient(create_app(config_dir=cfg)) as client:
        yield {"root": root, "registry": registry, "client": client, "n": itertools.count()}
    if old is None:
        os.environ.pop("LEAFGIT_CONFIG_DIR", None)
    else:
        os.environ["LEAFGIT_CONFIG_DIR"] = old


def _logs_dir(repo: Path) -> Path:
    folder = repo / ".paper_materials" / "02_experimental_logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _register(world: dict[str, Any]) -> tuple[str, Path]:
    """A new paper, made active; the one before is unregistered so the list stays short."""
    registry: ProjectRegistry = world["registry"]
    for old in registry.list_projects():
        registry.remove_project(old.name)
    name = f"p{next(world['n'])}"
    repo = world["root"] / name
    repo.mkdir()
    (repo / "main.tex").write_text(PAPER, encoding="utf-8")
    registry.add_project(name=name, local_path=repo, overleaf_id="local_only")
    registry.set_active(name)
    return name, repo


def _paper(world: dict[str, Any], setup: str, logs: str, span: str) -> tuple[str, Path, str]:
    name, repo = _register(world)
    if logs == "before-flag":
        (_logs_dir(repo) / "old.csv").write_text("acc,0.8\n", encoding="utf-8")
    kind, status = SETUPS[setup]
    manager = ReviewsManager(repo)
    manager.save_review(REVIEW, f"1. {COMMENTS[kind]}\n")
    manager.parse_review_markdown(REVIEW)
    triage(manager, REVIEW, kind)
    item = manager.get_matrix(REVIEW)[0]["item_id"]
    if status is not None:
        manager.update_item(REVIEW, item, status=status)
    # Stored as is: the span field's own refusal is checked separately.
    manager.update_item(REVIEW, item, target_location=span)
    manager.approve(REVIEW)
    time.sleep(0.002)  # A log written now gets a newer mtime than the baseline.
    folder = _logs_dir(repo)
    if logs in ("new-after-flag", "new-then-deleted", "new-seen-then-deleted"):
        (folder / "run.csv").write_text("acc,0.9\n", encoding="utf-8")
    elif logs == "uploaded-after-flag":
        reply = world["client"].post(
            "/api/materials/upload",
            params={"kind": "experiment"},
            files={"file": ("run.csv", b"acc,0.9\n", "text/csv")},
        )
        assert reply.status_code == 200, reply.text
    elif logs == "empty-after-flag":
        (folder / "run.csv").write_text("", encoding="utf-8")
    elif logs == "hidden-after-flag":
        (folder / ".run.csv").write_text("acc,0.9\n", encoding="utf-8")
    if logs == "new-seen-then-deleted":
        manager.get_matrix(REVIEW)  # The page looked: the item left Needs Exp.
    if logs in ("new-then-deleted", "new-seen-then-deleted"):
        (folder / "run.csv").unlink()
    return name, repo, item


CASES = [
    pytest.param(s, lg, sp, id=f"{s}|{lg}|{sp!r}")
    for s, lg, sp in itertools.product(SETUPS, LOGS, SPANS)
]


@pytest.mark.parametrize(("setup", "logs", "span"), CASES)
def test_every_surface_agrees_with_the_spec(
    world: dict[str, Any], setup: str, logs: str, span: str
) -> None:
    client: TestClient = world["client"]
    name, repo, item = _paper(world, setup, logs, span)
    want = _expected(setup, logs, span)

    # 1. What the page draws.
    shown = client.get(f"/api/reviews/{REVIEW}/matrix")
    assert shown.status_code == 200
    state = shown.json()["rows"][0]["autofix"]
    assert state["code"] == want
    assert state["allowed"] is (want == "ok")
    assert state["label"] == ("Awaiting Logs" if want == "needs_experiment" else "Auto-Fix")
    if want == "needs_experiment":
        assert ".paper_materials/02_experimental_logs/" in state["reason"]
    if want == "target_unresolved":
        assert "Target Span" in state["reason"] and "orchestra_review_rollback" in state["reason"]

    # 2. The Auto-Fix route.
    fix = client.post(f"/api/reviews/{REVIEW}/auto-fix", json={"item_id": item})
    if want == "ok":
        assert fix.status_code == 200, fix.text
        assert fix.json()["count"] == 1
    else:
        assert fix.status_code == 409, fix.text
        detail = fix.json()["detail"]
        assert detail["error"] == "autofix_blocked"
        assert detail["code"] == want
        assert detail["item_id"] == item

    # 3. The MCP tool: the span is the one the agent names, so only status and logs decide.
    mcp_want = want if want != "target_unresolved" else "ok"
    try:
        create_review_scoped_edit(REVIEW, item, "main.tex", 1, 3, "tighten", project=name)
        got = "ok"
    except ValueError as exc:
        got = next(
            code
            for code in ("rebuttal_only", "needs_experiment", "not_actionable", "target_unresolved")
            if f"({code})" in str(exc)
        )
    assert got == mcp_want


@pytest.mark.parametrize(("setup", "logs"), list(itertools.product(SETUPS, LOGS)))
def test_mcp_refuses_a_span_that_is_not_in_the_paper(
    world: dict[str, Any], setup: str, logs: str
) -> None:
    name, _repo, item = _paper(world, setup, logs, "TBD")
    for start, end in ((1, 99), (3, 1), (0, 2)):
        with pytest.raises(ValueError, match=r"Auto-Fix blocked \("):
            create_review_scoped_edit(REVIEW, item, "main.tex", start, end, "x", project=name)
    with pytest.raises(ValueError, match=r"Auto-Fix blocked \("):
        create_review_scoped_edit(REVIEW, item, "missing.tex", 1, 1, "x", project=name)


@pytest.mark.parametrize(("span", "resolves"), SPANS.items(), ids=[repr(s) for s in SPANS])
def test_the_span_field_takes_only_spans_in_the_paper(
    world: dict[str, Any], span: str, resolves: bool
) -> None:
    client: TestClient = world["client"]
    _name, repo, item = _paper(world, "text-pending", "none", "TBD")
    reply = client.patch(f"/api/reviews/{REVIEW}/items/{item}", json={"target_location": span})
    if resolves:
        assert reply.status_code == 200, reply.text
        assert reply.json()["item"]["autofix"]["code"] == "ok"
    else:
        assert reply.status_code == 400
        assert ReviewsManager(repo).get_matrix(REVIEW)[0]["target_location"] == "TBD"


def test_a_needs_exp_item_unlocks_after_upload_and_span(world: dict[str, Any]) -> None:
    """Acceptance criterion 1, step by step as the author does it."""
    client: TestClient = world["client"]
    _name, _repo, item = _paper(world, "experiment-flagged", "none", "TBD")

    def code() -> str:
        return str(client.get(f"/api/reviews/{REVIEW}/matrix").json()["rows"][0]["autofix"]["code"])

    assert code() == "needs_experiment"
    up = client.post(
        "/api/materials/upload",
        params={"kind": "experiment"},
        files={"file": ("ablation.csv", b"acc,0.91\n", "text/csv")},
    )
    assert up.status_code == 200
    assert code() == "target_unresolved"
    rows = client.get(f"/api/reviews/{REVIEW}/matrix").json()["rows"]
    assert rows[0]["status"] == "pending" and "ablation.csv" in rows[0]["experiment_evidence"]
    assert (
        client.patch(
            f"/api/reviews/{REVIEW}/items/{item}", json={"target_location": "main.tex:L3"}
        ).status_code
        == 200
    )
    assert code() == "ok"
    assert client.post(f"/api/reviews/{REVIEW}/auto-fix", json={"item_id": item}).status_code == 200


def test_auto_fix_of_a_whole_review_sends_only_the_allowed_items(world: dict[str, Any]) -> None:
    client: TestClient = world["client"]
    _name, repo = _register(world)
    manager = ReviewsManager(repo)
    manager.save_review(REVIEW, "".join(f"{i}. {c}\n" for i, c in enumerate(COMMENTS.values(), 1)))
    manager.parse_review_markdown(REVIEW)
    triage(manager, REVIEW, *COMMENTS)
    rows = manager.get_matrix(REVIEW)
    for row in rows:
        manager.update_item(REVIEW, row["item_id"], target_location="main.tex:L1-L2")
    fix = client.post(f"/api/reviews/{REVIEW}/auto-fix", json={})
    assert fix.status_code == 200
    body = fix.json()
    assert body["count"] == 2  # text + figure
    assert sorted(b["code"] for b in body["blocked"]) == ["needs_experiment", "rebuttal_only"]
    assert "R1-C1 -> main.tex:L1-L2" in body["dispatched"]["prompt"]
    assert "R1-C3" not in body["dispatched"]["prompt"]
