"""RA01: the model list of Edit with AI and the chat picker follows `ollama pull` within seconds.

The scanner keeps its five-minute cache for the agent CLIs (they cost a process each), but looks at
Ollama again after OLLAMA_RESCAN_TTL (OLLAMA_OFFLINE_RESCAN_TTL while its daemon is off).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from leafgit import model_scanner
from leafgit.model_scanner import ModelScanner


def _entry(*models: str) -> dict[str, Any]:
    return {
        "provider": "ollama",
        "status": "available" if models else "offline",
        "models": [{"id": m, "label": m} for m in models],
    }


@pytest.fixture
def scanner(monkeypatch: pytest.MonkeyPatch) -> tuple[ModelScanner, dict[str, Any], list[str]]:
    state: dict[str, Any] = {"ollama": _entry("a:1b")}
    seen: list[str] = []

    def fake_scan_provider(self: ModelScanner, provider: str) -> dict[str, Any]:
        seen.append(provider)
        if provider == "ollama":
            return dict(state["ollama"])
        return {"provider": provider, "status": "available", "models": []}

    monkeypatch.setattr(ModelScanner, "scan_provider", fake_scan_provider)
    return ModelScanner(ttl=300.0), state, seen


def _clock(monkeypatch: pytest.MonkeyPatch, now: list[float]) -> None:
    monkeypatch.setattr(model_scanner.time, "monotonic", lambda: now[0])


def test_a_pulled_model_shows_up_without_rescanning_the_cli_providers(
    scanner: tuple[ModelScanner, dict[str, Any], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    sc, state, seen = scanner
    now = [1000.0]
    _clock(monkeypatch, now)
    first = sc.scan()
    assert not first["cached"]
    assert [m["id"] for m in first["providers"]["ollama"]["models"]] == ["a:1b"]
    state["ollama"] = _entry("a:1b", "b:7b")  # `ollama pull b:7b`
    seen.clear()

    now[0] += model_scanner.OLLAMA_RESCAN_TTL - 1  # too soon: the cache answers
    assert [m["id"] for m in sc.scan()["providers"]["ollama"]["models"]] == ["a:1b"]
    assert seen == []

    now[0] += 2  # past the short TTL: only Ollama is looked at again
    later = sc.scan()
    assert later["cached"]
    assert [m["id"] for m in later["providers"]["ollama"]["models"]] == ["a:1b", "b:7b"]
    assert seen == ["ollama"]
    assert set(later["providers"]) == set(first["providers"])

    seen.clear()  # the new answer is cached again
    assert [m["id"] for m in sc.scan()["providers"]["ollama"]["models"]] == ["a:1b", "b:7b"]
    assert seen == []


def test_a_stopped_daemon_is_looked_at_less_often(
    scanner: tuple[ModelScanner, dict[str, Any], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    sc, state, seen = scanner
    now = [1000.0]
    _clock(monkeypatch, now)
    state["ollama"] = _entry()  # offline: no models
    sc.scan()
    seen.clear()
    now[0] += model_scanner.OLLAMA_RESCAN_TTL + 1
    sc.scan()
    assert seen == []  # still inside the longer offline TTL
    state["ollama"] = _entry("c:3b")  # `ollama serve`
    now[0] += model_scanner.OLLAMA_OFFLINE_RESCAN_TTL
    assert [m["id"] for m in sc.scan()["providers"]["ollama"]["models"]] == ["c:3b"]
    assert seen == ["ollama"]


def test_a_cache_without_ollama_is_served_as_it_is(
    scanner: tuple[ModelScanner, dict[str, Any], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    sc, _state, seen = scanner
    now = [1000.0]
    _clock(monkeypatch, now)
    sc._cache = {"claude": {"provider": "claude", "status": "available", "models": []}}
    sc._cached_at = now[0]
    now[0] += 100
    assert sc.scan()["providers"] == sc._cache
    assert seen == []


def test_antigravity_spelled_two_ways_is_one_provider_for_the_handoff(config_dir: Path) -> None:
    """RA02: a chat answered as "antigravity" and then as "agy" is not a hand-off."""
    from leafgit.agent_sessions import AgentSessionStore

    store = AgentSessionStore(config_dir=config_dir)
    sid = store.log_session(
        project="paper",
        agent_name="agy",
        session_title="t",
        user_intent="",
        agent_response_summary="",
    ).id
    assert store.last_assistant_model(sid) == ("", "")
    store.add_message(sid, "assistant", "hi", provider="antigravity", model_name="m1")
    assert store.last_assistant_model(sid) == ("agy", "m1")
    store.add_message(sid, "assistant", "hi", provider="claude", model_name="m2")
    assert store.last_assistant_model(sid) == ("claude", "m2")


@pytest.mark.parametrize(
    ("raw", "ok"),
    [
        ("", True),
        ("127.0.0.1:11434", True),
        ("http://gpu-box:11434", True),
        ("https://ollama.lan", True),
        ("javascript:x", False),
        ("ftp://host", False),
        ("http://", False),
        ("http://host:notaport", False),
    ],
)
def test_the_ollama_address_must_be_a_web_address(config_dir: Path, raw: str, ok: bool) -> None:
    """RA03: Settings > AI refuses an Ollama address that is not http(s)."""
    from fastapi.testclient import TestClient

    from leafgit.agent_stream import load_ai_settings, save_ai_settings
    from leafgit.web.app import create_app

    if ok:
        assert save_ai_settings(config_dir, ollama_url=raw)["ollama_url"] == raw
        return
    with pytest.raises(ValueError, match="Ollama address"):
        save_ai_settings(config_dir, ollama_url=raw)
    assert load_ai_settings(config_dir)["ollama_url"] == ""
    with TestClient(create_app(config_dir=config_dir)) as client:
        refused = client.put("/api/settings/ai", json={"ollama_url": raw})
        assert refused.status_code == 400 and "Ollama address" in refused.json()["detail"]
        assert client.get("/api/settings/ai").json()["ollama_url"] == ""


def test_a_chat_cannot_be_moved_to_a_provider_that_does_not_exist(
    config_dir: Path, sample_git_repo: Path
) -> None:
    """RA04: PATCH .../model took any name and left the chat with a provider no one can run."""
    from fastapi.testclient import TestClient

    from leafgit.registry import ProjectRegistry
    from leafgit.web.app import create_app

    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        made = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        )
        sid = made.json()["id"]
        refused = client.patch(f"/api/agent/sessions/{sid}/model", json={"agent_name": "nope"})
        assert refused.status_code == 400 and "Unknown provider" in refused.json()["detail"]
        assert client.get(f"/api/agent/sessions/{sid}").json()["session"]["agent_name"] == "claude"
        for name, stored in (("Antigravity", "antigravity"), ("OLLAMA", "ollama")):
            ok = client.patch(f"/api/agent/sessions/{sid}/model", json={"agent_name": name})
            assert ok.status_code == 200, (name, stored)
        assert (
            client.patch(
                f"/api/agent/sessions/{sid}/model", json={"agent_name": "antigravity"}
            ).json()["agent_name"]
            == "agy"
        )


# ---- RA11: the first scan never holds a page for 10-15 s --------------------------------------


def _slow_provider(monkeypatch: pytest.MonkeyPatch, release: Any, calls: list[str]) -> ModelScanner:
    def scan_provider(self: ModelScanner, provider: str) -> dict[str, Any]:
        calls.append(provider)
        release.wait(5)
        return {"provider": provider, "status": "available", "models": [{"id": "m", "label": "m"}]}

    monkeypatch.setattr(ModelScanner, "scan_provider", scan_provider)
    return ModelScanner(ttl=300.0)


def test_the_first_scan_answers_loading_and_finishes_in_the_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    release = threading.Event()
    calls: list[str] = []
    sc = _slow_provider(monkeypatch, release, calls)
    first = sc.scan(wait=False)
    assert first["loading"] and first["providers"] == {}
    # asked again while the scan runs: still loading, and no second scan is started
    assert sc.scan(wait=False)["loading"]
    assert sc.start_background_scan() is False
    release.set()
    assert sc._background is not None
    sc._background.join(5)
    done = sc.scan(wait=False)
    assert "loading" not in done and done["cached"] and not done.get("stale")
    assert set(done["providers"]) == set(model_scanner.SCAN_PROVIDERS)
    assert sorted(calls) == sorted(model_scanner.SCAN_PROVIDERS)  # once each, not once per ask


def test_an_old_answer_is_served_stale_while_a_new_scan_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    release = threading.Event()
    release.set()
    calls: list[str] = []
    sc = _slow_provider(monkeypatch, release, calls)
    sc.scan()  # the page's first look, waited for
    sc._cached_at = 1.0  # long ago (a 429 does the same on purpose)
    release.clear()
    stale = sc.scan(wait=False)
    assert stale["stale"] and stale["cached"] and set(stale["providers"]) == set(sc._cache)
    release.set()
    assert sc._background is not None
    sc._background.join(5)
    assert not sc.scan(wait=False).get("stale")


def test_callers_that_wait_share_one_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    release = threading.Event()
    calls: list[str] = []
    sc = _slow_provider(monkeypatch, release, calls)
    answers: list[dict[str, Any]] = []
    workers = [threading.Thread(target=lambda: answers.append(sc.scan())) for _ in range(3)]
    for worker in workers:
        worker.start()
    release.set()
    for worker in workers:
        worker.join(10)
    assert len(answers) == 3
    assert all(set(a["providers"]) == set(model_scanner.SCAN_PROVIDERS) for a in answers)
    assert len(calls) == len(model_scanner.SCAN_PROVIDERS)  # one scan for the three of them
    forced = sc.scan(refresh=True)  # Refresh always looks again
    assert not forced["cached"] and len(calls) == 2 * len(model_scanner.SCAN_PROVIDERS)


def test_the_route_and_the_warm_up(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from fastapi.testclient import TestClient

    from leafgit.web.app import create_app

    def scan_provider(self: ModelScanner, provider: str) -> dict[str, Any]:
        return {"provider": provider, "status": "available", "models": [{"id": "m", "label": "m"}]}

    monkeypatch.setattr(ModelScanner, "scan_provider", scan_provider)
    with TestClient(create_app(config_dir=config_dir)) as cold:  # tests start no scan
        assert cold.get("/api/agent/scanner?wait=false").json()["loading"] is True
        for _ in range(100):
            body = cold.get("/api/agent/scanner?wait=false").json()
            if "loading" not in body:
                break
            time.sleep(0.05)
        assert set(body["providers"]) == set(model_scanner.SCAN_PROVIDERS)
        assert cold.get("/api/agent/scanner").json()["cached"] is True  # blocking form, same data
    with TestClient(create_app(config_dir=config_dir, warm_scanner=True)) as warm:
        for _ in range(100):  # started with the server, before any page asked
            body = warm.get("/api/agent/scanner?wait=false").json()
            if "loading" not in body:
                break
            time.sleep(0.05)
        assert set(body["providers"]) == set(model_scanner.SCAN_PROVIDERS)
