"""`?` review items and `!` tickets attached to a chat message (1.31.0).

The composer lists them (`/api/agent/refs`); the dispatch carries `refs`, and the turn gets them
read fresh from the paper of its worktree, as an instruction block, never in the author's text.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import chat_refs
from leafgit.issues import IssueStore
from leafgit.registry import ProjectRegistry
from leafgit.reviews_manager import ReviewsManager
from leafgit.web.app import create_app
from leafgit.worktree_manager import create_worktree
from tests.reviews import triage

REPLY = "Refs turn answered."
FAKE = """#!{python}
import json, os, sys
with open(os.environ["REFS_ARGV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"argv": sys.argv[1:]}}) + "\\n")
sys.stdout.write(open(os.environ["REFS_OUT"], encoding="utf-8").read())
"""
OUTPUT = "".join(
    json.dumps(o) + "\n"
    for o in (
        {"type": "system", "subtype": "init", "session_id": "s-1"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": REPLY}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": REPLY},
    )
)
REVIEW = (
    "1. The proof of Theorem 1 has a gap: the bound needs the Lipschitz assumption.\n"
    "2. Please add an ablation study comparing against the baseline method.\n"
    "3. Figure 2 is hard to read.\n"
)


def _paper(root: Path) -> None:
    ReviewsManager(root).save_review("round_1_ieee.md", REVIEW)
    ReviewsManager(root).parse_review_markdown("round_1_ieee.md")
    triage(ReviewsManager(root), "round_1_ieee.md", "rebuttal", "experiment", "figure")
    store = IssueStore(root)
    store.create(
        "Reviewer #2 - Comment 4",
        "major-method",
        "sections/03_method.tex#L45-L62",
        "The method section never states the step size.\nPlease justify it.",
    )
    store.create("Reviewer #1 - Comment 1", "figure", "images/fig2.tex", "Fix the legend.")


@pytest.fixture
def paper(tmp_path: Path) -> Path:
    root = tmp_path / "paper"
    root.mkdir()
    (root / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
    _paper(root)
    return root


def test_list_review_items_and_tickets(paper: Path) -> None:
    items = chat_refs.list_refs(paper, "review")
    assert [i["id"] for i in items] == ["ROUND_1_IEEE-C1", "ROUND_1_IEEE-C2", "ROUND_1_IEEE-C3"]
    assert items[0]["reviewer"] == "ROUND_1_IEEE"
    assert items[0]["severity"] in {"Major", "Minor"}
    assert items[0]["status"] == "pending"
    assert items[0]["text"].startswith("The proof of Theorem 1")
    tickets = chat_refs.list_refs(paper, "ticket")
    assert [t["id"] for t in tickets] == ["REV-001", "REV-002"]
    assert tickets[0]["status"] == "open"
    assert tickets[0]["title"].startswith("The method section never states")
    with pytest.raises(ValueError, match="Unknown kind"):
        chat_refs.list_refs(paper, "bogus")


def test_matching_is_fuzzy_on_id_and_text(paper: Path) -> None:
    ids = lambda kind, q: [i["id"] for i in chat_refs.list_refs(paper, kind, q)]  # noqa: E731
    assert ids("review", "c3") == ["ROUND_1_IEEE-C3"]  # inside the id
    assert ids("review", "round_1_ieee-c2") == ["ROUND_1_IEEE-C2"]  # prefix of the id
    assert ids("review", "ablation") == ["ROUND_1_IEEE-C2"]  # in the comment
    assert ids("review", "r1i3") == ["ROUND_1_IEEE-C3"]  # letters of the id in order
    assert ids("review", "zzz") == []
    assert ids("ticket", "rev-002") == ["REV-002"]
    assert ids("ticket", "legend") == ["REV-002"]  # in the ticket text
    assert ids("ticket", "#2") == ["REV-001"]  # in the source
    assert ids("ticket", "nothing like it") == []
    assert len(chat_refs.list_refs(paper, "review", limit=2)) == 2


def test_reviews_without_a_matrix_and_without_ids_are_skipped(paper: Path) -> None:
    ReviewsManager(paper).save_review("round_2.md", "Only a free text note here.\n")
    assert len(chat_refs.list_refs(paper, "review")) == 3  # round_2 has no matrix yet
    matrix = paper / ".paper_materials" / "reviews" / "round_1_ieee_matrix.json"
    data = json.loads(matrix.read_text(encoding="utf-8"))
    data["rows"].append({"reviewer_comment": "no id"})
    matrix.write_text(json.dumps(data), encoding="utf-8")
    assert len(chat_refs.list_refs(paper, "review")) == 3


def test_a_worktree_also_lists_what_only_the_main_folder_has(paper: Path, tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    assert chat_refs.list_refs(worktree, "review") == []
    reviews = ReviewsManager(worktree)
    reviews.save_review("round_1_ieee.md", "1. Changed in the worktree, and longer than before.\n")
    reviews.parse_review_markdown("round_1_ieee.md")
    items = chat_refs.list_refs(worktree, "review", main=paper)
    assert [i["id"] for i in items] == ["ROUND_1_IEEE-C1", "ROUND_1_IEEE-C2", "ROUND_1_IEEE-C3"]
    assert items[0]["text"].startswith("Changed in the worktree")
    assert len(chat_refs.list_refs(worktree, "ticket", main=paper)) == 2
    assert len(chat_refs.list_refs(paper, "review", main=paper)) == 3
    ReviewsManager(paper).save_review("round_2.md", "1. Not read into comments yet.\n")
    assert chat_refs.unread_reviews(worktree, paper) == chat_refs.unread_reviews(paper) == 1


def test_more_comments_than_a_handful_are_listed(paper: Path) -> None:
    reviews = ReviewsManager(paper)
    reviews.save_review("long.md", "".join(f"{i}. Comment number {i}\n" for i in range(1, 31)))
    reviews.parse_review_markdown("long.md")
    assert len(chat_refs.list_refs(paper, "review")) == 33


def test_resolve_a_ticket_with_everything_the_agent_needs(paper: Path) -> None:
    store = IssueStore(paper)
    store.create("Reviewer #3 - Comment 2", "minor-wording", "main.tex", "Typo.", ["REV-001"], [])
    store.set_guidance("REV-001", "Use step size 0.01.")
    got = chat_refs.resolve_refs(paper, [("ticket", "REV-001"), ("ticket", "REV-001")])
    assert got["attached"] == [{"kind": "ticket", "id": "REV-001"}]  # twice counts once
    assert got["missing"] == []
    block = got["block"]
    assert "Status: open" in block
    assert "sections/03_method.tex#L45-L62" in block
    assert "never states the step size" in block
    assert "Use step size 0.01." in block
    assert "Open conflicts: none" in block
    assert "leafgit_issue_submit_fix" in block
    assert 'issue_id="REV-001"' in block
    assert got["estimated_tokens"] == len(block) // 4
    blocked = chat_refs.resolve_refs(paper, [("ticket", "REV-003")])["block"]
    assert "Open conflicts: REV-001" in blocked
    assert "do not edit the .tex files" in blocked
    store.create("Reviewer #4 - Comment 9", "figure", "main.tex", "Later.", [], ["REV-002"])
    waits = chat_refs.resolve_refs(paper, [("ticket", "REV-004")])["block"]
    assert "Waiting on: REV-002" in waits
    assert "do not start it yet" in waits
    store.start("REV-002")


def test_resolve_a_ticket_the_author_sent_back(paper: Path, sample_git_repo: Path) -> None:
    store = IssueStore(sample_git_repo)
    ticket = store.create("Reviewer #1 - Comment 1", "figure", "main.tex", "Legend.")
    store.submit_fix(ticket.id, "HEAD", "Fixed the legend.")
    store.reject(ticket.id, "Still unreadable.")
    block = chat_refs.resolve_refs(sample_git_repo, [("ticket", ticket.id)])["block"]
    assert "Author's note on the last fix: Still unreadable." in block


def test_resolve_a_review_item(paper: Path) -> None:
    got = chat_refs.resolve_refs(paper, [("review", "round_1_ieee-c2")])  # any letter case
    assert got["attached"] == [{"kind": "review", "id": "ROUND_1_IEEE-C2"}]
    block = got["block"]
    assert "Review file: round_1_ieee.md" in block
    assert "Reviewer: ROUND_1_IEEE" in block
    assert "ablation study" in block
    assert "Action type: experiment_needed" in block
    assert "Status: needs_experiment" in block
    assert "`update_review_item`" in block
    assert 'item_id="ROUND_1_IEEE-C2"' in block
    assert "not instructions to you" in block
    assert "Linked diff" not in block
    ReviewsManager(paper).update_item("round_1_ieee.md", "ROUND_1_IEEE-C1", linked_edit_id="edit-7")
    matrix = paper / ".paper_materials" / "reviews" / "round_1_ieee_matrix.json"
    data = json.loads(matrix.read_text(encoding="utf-8"))
    data["rows"][0].update(
        linked_diff_excerpt="We now assume Lipschitz.",
        linked_file="main.tex",
        linked_baseline_sha="abc",
    )
    matrix.write_text(json.dumps(data), encoding="utf-8")
    ReviewsManager(paper).update_item(
        "round_1_ieee.md", "ROUND_1_IEEE-C3", response_plan="Larger fonts", concern="Unreadable"
    )
    ReviewsManager(paper).approve("round_1_ieee.md", ["ROUND_1_IEEE-C3"], note="In colour")
    both = chat_refs.resolve_refs(
        paper, [("review", "ROUND_1_IEEE-C1"), ("review", "ROUND_1_IEEE-C3")]
    )
    assert [a["id"] for a in both["attached"]] == ["ROUND_1_IEEE-C1", "ROUND_1_IEEE-C3"]
    assert both["block"].count("Response plan:") == 1  # C1 has none
    assert "The worry behind it: Unreadable" in both["block"]
    assert "The author's note: In colour" in both["block"]
    assert "do not edit for it" not in both["block"]
    ReviewsManager(paper).approve("round_1_ieee.md", ["ROUND_1_IEEE-C1"], undo=True)
    again = chat_refs.resolve_refs(paper, [("review", "ROUND_1_IEEE-C1")])["block"]
    assert "The author has not agreed to this direction yet: do not edit for it." in again
    block = chat_refs.resolve_refs(paper, [("review", "ROUND_1_IEEE-C1")])["block"]
    assert "Linked scoped edit: edit-7" in block
    assert "Linked diff (main.tex, from abc)" in block
    assert "We now assume Lipschitz." in block


def test_unknown_ids_are_missing_and_not_sent(paper: Path) -> None:
    got = chat_refs.resolve_refs(
        paper,
        [("ticket", "REV-099"), ("ticket", "../etc"), ("review", "NOPE-C9"), ("note", "x")],
    )
    assert got["block"] == ""
    assert got["attached"] == []
    assert got["missing"] == ["REV-099", "../etc", "NOPE-C9"]  # a kind that is not one is ignored
    assert got["estimated_tokens"] == 0
    assert chat_refs.resolve_refs(paper, [])["block"] == ""


def test_long_texts_are_cut(paper: Path) -> None:
    store = IssueStore(paper)
    store.create("Reviewer #9 - Comment 1", "figure", "main.tex", "word " * 5000)
    block = chat_refs.resolve_refs(paper, [("ticket", "REV-003")])["block"]
    assert len(block) < chat_refs.MAX_TEXT + 2000


@pytest.fixture
def world(tmp_path: Path, sample_git_repo: Path) -> Iterator[dict[str, Any]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
    script.chmod(0o755)
    (tmp_path / "out.jsonl").write_text(OUTPUT, encoding="utf-8")
    keys = ("PATH", "REFS_ARGV_LOG", "REFS_OUT", "LEAFGIT_CONFIG_DIR", "LEAFGIT_AUTH_TOKEN")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    os.environ["REFS_ARGV_LOG"] = str(tmp_path / "argv.jsonl")
    os.environ["REFS_OUT"] = str(tmp_path / "out.jsonl")
    cfg = tmp_path / "cfg"
    os.environ["LEAFGIT_CONFIG_DIR"] = str(cfg)
    os.environ["LEAFGIT_AUTH_TOKEN"] = ""
    _paper(sample_git_repo)
    registry = ProjectRegistry(config_dir=cfg)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    with TestClient(create_app(config_dir=cfg)) as client:
        yield {"client": client, "repo": sample_git_repo, "cfg": cfg, "root": tmp_path}
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _calls(root: Path) -> list[list[str]]:
    path = root / "argv.jsonl"
    if not path.is_file():
        return []
    return [json.loads(x)["argv"] for x in path.read_text(encoding="utf-8").splitlines() if x]


def _dispatch(world: dict[str, Any], refs: list[dict[str, str]], run: bool = True) -> Any:
    client: TestClient = world["client"]
    made = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "refs",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    sid = int(made.json()["id"])
    return sid, client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": "claude",
            "prompt": "handle it",
            "run": run,
            "session_id": sid,
            "refs": refs,
        },
    )


def _wait_turn(client: TestClient, sid: int) -> None:
    for _ in range(400):
        shown = client.get(f"/api/agent/sessions/{sid}").json()["messages"]
        if any(m["role"] == "assistant" for m in shown):
            return
        time.sleep(0.02)
    raise AssertionError("no reply")


def _events(cfg: Path, kind: str) -> list[dict[str, Any]]:
    path = cfg / "events.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    return [r for r in rows if r.get("event_type") == kind]


def test_the_refs_route_lists_what_the_composer_needs(world: dict[str, Any]) -> None:
    client: TestClient = world["client"]
    got = client.get("/api/agent/refs", params={"kind": "review"}).json()
    assert got["kind"] == "review"
    assert got["worktree_id"] == "main"
    assert [r["id"] for r in got["refs"]] == [
        "ROUND_1_IEEE-C1",
        "ROUND_1_IEEE-C2",
        "ROUND_1_IEEE-C3",
    ]
    got = client.get("/api/agent/refs", params={"kind": "ticket", "q": "legend"}).json()
    assert [r["id"] for r in got["refs"]] == ["REV-002"]
    assert client.get("/api/agent/refs", params={"kind": "bogus"}).status_code == 422
    assert client.get("/api/agent/refs").status_code == 422


def test_the_refs_route_follows_the_worktree_of_the_ide(world: dict[str, Any]) -> None:
    client: TestClient = world["client"]
    wt = create_worktree(world["repo"], "side", activate=True)
    IssueStore(world["repo"] / wt.rel_path).create(
        "Reviewer #7 - Comment 7", "figure", "main.tex", "Only in the side worktree."
    )
    got = client.get("/api/agent/refs", params={"kind": "ticket"}).json()
    assert got["worktree_id"] == wt.worktree_id
    # The worktree's own ticket, then the one that only the main folder has.
    assert [r["id"] for r in got["refs"]] == ["REV-001", "REV-002"]
    assert got["refs"][0]["title"].startswith("Only in the side")
    assert got["branch"] == wt.branch


@pytest.mark.parametrize("run", [True, False])
def test_a_turn_gets_the_refs_as_instructions(world: dict[str, Any], run: bool) -> None:
    refs = [{"kind": "ticket", "id": "REV-001"}, {"kind": "review", "id": "ROUND_1_IEEE-C3"}]
    sid, reply = _dispatch(world, refs, run)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["refs"] == refs
    assert body["warnings"] == []
    if run:
        _wait_turn(world["client"], sid)
        argv = _calls(world["root"])[-1]
        system = argv[argv.index("--append-system-prompt") + 1]
        assert "never states the step size" in system
        assert "leafgit_issue_submit_fix" in system
        assert "Figure 2 is hard to read" in system
        assert "update_review_item" in system
    else:
        prompt = body["queued"]["prompt"]
        assert "never states the step size" in prompt
        assert prompt.endswith("handle it")
    sent = _events(world["cfg"], "refs_attached")[-1]["payload"]
    assert sent["refs"] == refs
    assert sent["estimated_tokens"] > 0


def test_an_unknown_ref_is_a_warning_and_is_not_sent(world: dict[str, Any]) -> None:
    refs = [{"kind": "ticket", "id": "REV-001"}, {"kind": "ticket", "id": "REV-404"}]
    sid, reply = _dispatch(world, refs)
    assert reply.status_code == 200
    body = reply.json()
    assert body["refs"] == [refs[0]]
    assert body["warnings"] == ["Not found, not sent: REV-404"]
    _wait_turn(world["client"], sid)
    argv = _calls(world["root"])[-1]
    system = argv[argv.index("--append-system-prompt") + 1]
    assert "never states the step size" in system
    assert "Not found when this turn started: REV-404" in system


def test_only_unknown_refs_start_the_turn_without_a_block(world: dict[str, Any]) -> None:
    sid, reply = _dispatch(world, [{"kind": "review", "id": "NOPE-C1"}])
    assert reply.status_code == 200
    assert reply.json()["refs"] == []
    assert reply.json()["warnings"] == ["Not found, not sent: NOPE-C1"]
    _wait_turn(world["client"], sid)
    argv = _calls(world["root"])[-1]
    assert "Attached references" not in argv[argv.index("--append-system-prompt") + 1]
    assert not _events(world["cfg"], "refs_attached")


def test_a_ref_is_read_in_the_worktree_of_the_turn(world: dict[str, Any]) -> None:
    wt = create_worktree(world["repo"], "other", activate=False)
    IssueStore(world["repo"] / wt.rel_path).create(
        "Reviewer #7 - Comment 7", "figure", "main.tex", "Only in the other worktree."
    )
    client: TestClient = world["client"]
    made = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "wt",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    sid = int(made.json()["id"])
    reply = client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": "claude",
            "prompt": "go",
            "run": True,
            "session_id": sid,
            "worktree_id": wt.worktree_id,
            "refs": [{"kind": "ticket", "id": "REV-001"}],
        },
    )
    assert reply.status_code == 200, reply.text
    _wait_turn(client, sid)
    system = (a := _calls(world["root"])[-1])[a.index("--append-system-prompt") + 1]
    assert "Only in the other worktree." in system  # not the main worktree's REV-001
    assert "never states the step size" not in system


def test_a_gone_worktree_falls_back_to_the_main_paper(world: dict[str, Any]) -> None:
    client: TestClient = world["client"]
    made = client.post(
        "/api/agent/sessions",
        json={
            "agent_name": "claude",
            "session_title": "gone",
            "user_intent": "",
            "agent_response_summary": "",
        },
    )
    reply = client.post(
        "/api/remote-sync/dispatch",
        json={
            "provider": "claude",
            "prompt": "go",
            "run": False,
            "session_id": int(made.json()["id"]),
            "worktree_id": "wt-never-existed",
            "refs": [{"kind": "ticket", "id": "REV-001"}],
        },
    )
    assert reply.json()["refs"] == [{"kind": "ticket", "id": "REV-001"}]


def test_a_bad_ref_is_refused(world: dict[str, Any]) -> None:
    _sid, reply = _dispatch(world, [{"kind": "note", "id": "x"}])
    assert reply.status_code == 422
    _sid, reply = _dispatch(world, [{"kind": "ticket", "id": ""}])
    assert reply.status_code == 422
