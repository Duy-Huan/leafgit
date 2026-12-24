"""Branches the other tests left out: the quiet side of an `if`, an exhausted loop."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from leafgit import agent_runner, desktop, plugins
from leafgit.agent_sessions import AgentSessionStore
from leafgit.bib_manager import (
    BibManager,
    PaperReader,
    ScholarResult,
    _parse_fields,
    verify_citations,
)
from leafgit.compiler import parse_latex_log
from leafgit.event_bus import EventBus, FileLock, SyncEvent
from leafgit.git_ops import GitManager
from leafgit.issues import IssueStore
from leafgit.materials import MATERIALS_DIR_NAME, MaterialsManager
from leafgit.registry import ProjectRegistry
from leafgit.scoped_edit import ScopedEditStore

# --- agent_runner -------------------------------------------------------------------------


def test_every_attempt_says_there_is_no_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from leafgit.agent_stream import StreamResult

    calls: list[list[str]] = []

    def fake_run(argv: list[str], _cwd: Path, **_kwargs: Any) -> StreamResult:
        calls.append(argv)
        return StreamResult(returncode=1, stdout="", stderr="No conversation found")

    monkeypatch.setattr(agent_runner, "_run_stream", fake_run)
    with pytest.raises(agent_runner.AgentError, match="failed"):
        agent_runner.run_agent("claude", "hi", tmp_path, session_uid="0" * 31 + "1")
    assert len(calls) == 2  # --resume, then --session-id: neither stopped the loop


# --- agent_sessions -----------------------------------------------------------------------


def test_sessions_without_a_repo_and_a_handoff_without_goal(config_dir: Path) -> None:
    store = AgentSessionStore(config_dir=config_dir)
    session = store.log_session(
        project="p",
        agent_name="claude",
        session_title="Bare",
        user_intent="",
        agent_response_summary="",
    )
    msg = store.add_message(session.id, "user", "hello")  # no repo_path: nothing mirrored
    assert msg.content == "hello"
    pinned = store.update_pins(session.id, ["main.tex"])  # no repo_path either
    assert pinned is not None and pinned.pinned_files == ["main.tex"]
    handoff = store.build_handoff_context(session.id) or ""
    assert "Initial Goal" not in handoff and "Progress Summary" not in handoff


def test_handoff_with_a_goal_but_no_progress_summary(config_dir: Path) -> None:
    store = AgentSessionStore(config_dir=config_dir)
    session = store.log_session(
        project="p",
        agent_name="claude",
        session_title="Goal only",
        user_intent="Write the intro",
        agent_response_summary="",
    )
    handoff = store.build_handoff_context(session.id) or ""
    assert "Initial Goal" in handoff and "Progress Summary" not in handoff


# --- bib_manager --------------------------------------------------------------------------


def test_a_quoted_value_that_never_closes_is_taken_to_the_end() -> None:
    assert _parse_fields('title = "abc')[0] == {"title": "abc"}


class _Scholar:
    def __init__(self, result: ScholarResult | None) -> None:
        self.result = result

    def search_and_fetch_bibtex(self, _query: str) -> ScholarResult | None:
        return self.result


def _bib(tmp_path: Path) -> Path:
    path = tmp_path / "refs.bib"
    path.write_text("@article{smith2025,\n  title={Local},\n  year={2025}\n}\n", encoding="utf-8")
    return path


def test_scholar_without_an_answer_or_without_an_entry_keeps_the_original(tmp_path: Path) -> None:
    bib = _bib(tmp_path)
    assert BibManager(_Scholar(None)).normalize_file(bib)["updated"] == []
    empty = ScholarResult(bibtex="not bibtex at all", scholar_url="https://s")
    assert BibManager(_Scholar(empty)).normalize_file(bib)["updated"] == []
    assert "smith2025" in bib.read_text(encoding="utf-8")


def test_scholar_page_link_is_added_only_when_the_entry_has_none(tmp_path: Path) -> None:
    bib = _bib(tmp_path)
    plain = ScholarResult(
        bibtex="@article{x,\n  title={Local},\n  year={2025}\n}",
        scholar_url="https://s",
        paper_url="",
    )
    assert BibManager(_Scholar(plain)).normalize_file(bib)["updated"] == ["smith2025"]
    has_url = ScholarResult(
        bibtex="@article{x,\n  title={Local},\n  url={https://own}\n}",
        scholar_url="https://s",
        paper_url="https://other",
    )
    assert BibManager(_Scholar(has_url)).normalize_file(bib)["updated"] == ["smith2025"]
    assert "https://own" in bib.read_text(encoding="utf-8")
    assert "https://other" not in bib.read_text(encoding="utf-8")


def test_a_cached_link_that_leaves_the_cache_is_not_followed(
    sample_git_repo: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    outside = tmp_path / "elsewhere.pdf"
    outside.write_bytes(b"%PDF-1.4")
    (cache / "evil.pdf").symlink_to(outside)
    reader = PaperReader(sample_git_repo, cache_dir=cache)
    chosen = reader._safe_pdf_cache_path("evil")
    assert chosen.parent == cache.resolve() and chosen.name.startswith("paper_")


def test_a_pdf_already_in_the_cache_is_not_downloaded_again(
    sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "cached2020.pdf").write_bytes(b"not a pdf")
    reader = PaperReader(sample_git_repo, cache_dir=cache)
    reader.save_knowledge({"cached2020": {"title": "T", "open_access_pdf": "https://x/y.pdf"}})

    def no_network(*_args: Any, **_kwargs: Any) -> httpx.Response:
        raise AssertionError("downloaded a paper that is cached")

    monkeypatch.setattr(httpx.Client, "get", no_network)
    out = reader.read_paper("cached2020", sample_git_repo / "refs.bib")
    assert out["pdf_cached"] is False and out["pdf_url"] == "https://x/y.pdf"


def test_an_empty_key_in_a_cite_list_is_skipped(sample_git_repo: Path) -> None:
    (sample_git_repo / "main.tex").write_text("\\cite{a,, b , }\n", encoding="utf-8")
    report = verify_citations(sample_git_repo, sample_git_repo / "refs.bib")
    assert report["missing_in_bib"] == ["a", "b"]


# --- compiler -----------------------------------------------------------------------------


def test_an_error_on_the_last_line_has_no_line_number() -> None:
    errors, _ = parse_latex_log("! Undefined control sequence.")
    assert errors[0].line is None


# --- desktop ------------------------------------------------------------------------------


def test_recent_server_profiles_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEAFGIT_APP_DIR", str(tmp_path))
    fresh = tmp_path / "firefox-remote-box.abc"
    fresh.mkdir()
    desktop.forget_server_profiles("box", older_than=3600)
    assert fresh.exists()
    desktop.forget_server_profiles("box")
    assert not fresh.exists()


def test_the_sign_in_wait_ends_when_the_time_is_up(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Proc:
        def poll(self) -> None:
            raise AssertionError("polled after the deadline")

    monkeypatch.setattr(desktop, "LOGIN_TIMEOUT", 60)  # the deadline is already now
    with pytest.raises(desktop.DesktopError, match="time ran out"):
        desktop.Desktop(config_dir)._await_cookies("overleaf", Proc(), "", None)  # type: ignore[arg-type]


# --- event_bus ----------------------------------------------------------------------------


def test_a_lock_that_was_never_taken_can_be_left(tmp_path: Path) -> None:
    lock = FileLock(tmp_path / "x.lock")
    assert lock.__exit__(None, None, None) is None


def test_a_closed_subscriber_loop_is_skipped(config_dir: Path) -> None:
    bus = EventBus(config_dir=config_dir)
    loop = asyncio.new_event_loop()
    loop.close()
    queue: asyncio.Queue[SyncEvent] = asyncio.Queue()
    bus._subscribers[queue] = loop
    bus.publish_sync(SyncEvent(event_type="t", message="m"))
    assert queue.empty()


# --- git_ops ------------------------------------------------------------------------------


def test_a_repo_without_commits_has_nothing_to_push(tmp_path: Path) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin", str(tmp_path / "o")]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    state = GitManager(repo).remote_state()
    assert state["remote"] is True and state["ahead"] == 0 and state["upstream"] == ""


def test_comparing_with_a_branch_that_does_not_exist(sample_git_repo: Path) -> None:
    assert GitManager(sample_git_repo)._compare_with_head("no-such-branch") == (0, 0, [])


def test_a_locked_worktree_is_listed(sample_git_repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "wt"
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "side", str(other)], cwd=sample_git_repo, check=True
    )
    subprocess.run(["git", "worktree", "lock", str(other)], cwd=sample_git_repo, check=True)
    names = {w["branch"] for w in GitManager(sample_git_repo).list_worktrees()}
    assert "side" in names


# --- issues -------------------------------------------------------------------------------


def test_guidance_on_a_ticket_that_is_not_blocked(sample_git_repo: Path) -> None:
    store = IssueStore(sample_git_repo)
    store.create("Reviewer", "minor-wording", "main.tex#L3-L4")
    assert store.set_guidance("REV-001", "Keep it short.").status == "open"


# --- materials ----------------------------------------------------------------------------


def test_an_idea_that_is_not_a_file_is_not_listed(sample_git_repo: Path) -> None:
    mgr = MaterialsManager(sample_git_repo)
    base = sample_git_repo / MATERIALS_DIR_NAME
    base.mkdir()
    (base / "01_idea_summary.md").mkdir()  # ensure_structure leaves what exists alone
    assert [i for i in mgr.list_materials() if i.kind == "idea"] == []


# --- registry -----------------------------------------------------------------------------


def test_removing_a_project_that_is_not_active_keeps_the_active_one(
    config_dir: Path, tmp_path: Path
) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project("a", tmp_path / "a", "ol_a")
    reg.add_project("b", tmp_path / "b", "ol_b")
    reg.remove_project("b")
    active = reg.get_active()
    assert active is not None and active.name == "a"


def test_node_settings_change_one_field_at_a_time(config_dir: Path) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    assert reg.set_node_config(node_role="secondary")["node_role"] == "secondary"
    assert reg.set_node_config(device_name=" laptop ")["device_name"] == "laptop"
    assert reg.get_node_config()["node_role"] == "secondary"


# --- scoped_edit --------------------------------------------------------------------------


def test_a_follow_up_keeps_an_accepted_proposal_accepted(tmp_path: Path) -> None:
    repo = tmp_path / "paper"
    repo.mkdir()
    (repo / "main.tex").write_text("one\ntwo\n", encoding="utf-8")
    store = ScopedEditStore(repo)
    first = store.create_task("p", "main.tex", 1, 1, "change")
    store.submit_proposal(first.edit_id, "uno")
    store.accept_task(first.edit_id)
    store.create_task("p", "main.tex", 1, 1, "again", previous_edit_id=first.edit_id)
    earlier = store.get_task(first.edit_id)
    assert earlier is not None and earlier.status == "accepted"


# --- plugins ------------------------------------------------------------------------------


def test_reset_needs_no_sudo_when_nothing_is_installed_over_the_shipped_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = tmp_path / "usr" / "overleaf"
    bundled.mkdir(parents=True)
    (bundled / "plugin.json").write_text('{"version": "1"}', encoding="utf-8")
    monkeypatch.setattr(plugins, "BUNDLED", tmp_path / "usr")
    monkeypatch.setattr(plugins, "UPDATED", tmp_path / "var")

    def no_sudo(*_command: str) -> None:
        raise AssertionError("sudo for nothing")

    monkeypatch.setattr(plugins, "_sudo", no_sudo)
    plugins.reset("overleaf")
