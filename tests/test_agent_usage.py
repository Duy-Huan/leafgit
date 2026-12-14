"""Usage limits of the AI agents: parsing, fake CLIs, the cache and the API."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import agent_runner, agent_usage
from leafgit.agent_usage import (
    AgentUsageTracker,
    claude_statusline_settings,
    claude_usage_path,
    merge_codex_windows,
    parse_agy_usage,
    parse_claude_rate_limit_event,
    parse_claude_statusline_payload,
    parse_codex_rate_limits,
    read_agy_usage,
    read_claude_usage,
    read_codex_usage,
    record_claude_usage,
)
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app

Fake = Callable[[str, str], Path]


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git") or "git")  # chat turns snapshot with Git
    monkeypatch.setenv("PATH", str(bin_dir))

    def install(name: str, body: str) -> Path:
        script = bin_dir / name
        script.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n{body}\n")
        script.chmod(0o755)
        return script

    return install


def window(wid: str, used: float | None, resets: int | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": wid, "label": wid, "used_percent": used, "resets_at": resets, **extra}


# ---- helpers ---------------------------------------------------------------


def test_small_helpers() -> None:
    assert agent_usage._as_float(True) is None and agent_usage._as_float(2) == 2.0
    assert agent_usage._as_int("x") is None and agent_usage._as_int(2.9) == 2
    assert agent_usage._clamp_percent(150) == 100.0 and agent_usage._clamp_percent(-3) == 0.0
    assert agent_usage._iso_to_epoch("2026-12-13T04:24:08Z") == 1797135848
    assert agent_usage._iso_to_epoch("nope") is None
    assert agent_usage._iso_to_epoch("") is None and agent_usage._iso_to_epoch(5) is None
    assert agent_usage._window_label("five_hour") == "5-hour"
    assert agent_usage._window_label("other_kind") == "other kind"
    assert agent_usage._window_label("x", "Fallback") == "Fallback"
    label = agent_usage._duration_label
    assert label(None, "P") == "P" and label(0, "P") == "P"
    assert label(300, "P") == "5-hour" and label(10080, "P") == "7-day"
    assert label(2880, "P") == "2-day" and label(120, "P") == "2-hour" and label(7, "P") == "7m"
    assert agent_usage._utilization_to_percent(0.5) == 50.0
    assert agent_usage._utilization_to_percent(42) == 42.0
    assert agent_usage._utilization_to_percent("x") is None


# ---- Codex -----------------------------------------------------------------


def codex_payload() -> dict[str, Any]:
    return {
        "rateLimits": {
            "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1000},
            "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": 2000},
            "rateLimitReachedType": None,
        }
    }


def test_parse_codex_rate_limits() -> None:
    windows = parse_codex_rate_limits(codex_payload())
    assert [(w["label"], w["used_percent"], w["resets_at"]) for w in windows] == [
        ("5-hour", 12.0, 1000),
        ("7-day", 40.0, 2000),
    ]
    single = {"rateLimitsByLimitId": {"codex": codex_payload()["rateLimits"]}}
    assert [w["id"] for w in parse_codex_rate_limits(single)] == ["primary", "secondary"]
    many = {
        "rateLimitsByLimitId": {
            "codex": {"limitName": "Codex", "primary": {"usedPercent": 1}},
            "other": {"primary": {"usedPercent": 2}, "secondary": "bad"},
            "junk": "bad",
        }
    }
    parsed = parse_codex_rate_limits(many)
    assert [(w["id"], w["label"]) for w in parsed] == [
        ("codex:primary", "Codex · Primary"),
        ("other:primary", "other · Primary"),
    ]
    empty_multi = {"rateLimitsByLimitId": {"a": "x", "b": "y"}, "rateLimits": {"primary": {}}}
    assert parse_codex_rate_limits(empty_multi) == [
        {
            "id": "primary",
            "label": "Primary",
            "used_percent": None,
            "resets_at": None,
            "disabled": False,
            "status": "",
        }
    ]
    assert parse_codex_rate_limits({}) == []


def test_merge_codex_windows_keeps_what_an_update_omits() -> None:
    known = [window("primary", 10.0, 100, label="5-hour"), {"label": "no id"}]
    update = [window("primary", None, None, label="", status="rate_limit_reached"), {"x": 1}]
    update.append(window("secondary", 5.0, 9, label="7-day"))
    merged = {w["id"]: w for w in merge_codex_windows(known, update)}
    assert merged["primary"]["used_percent"] == 10.0 and merged["primary"]["resets_at"] == 100
    assert merged["primary"]["label"] == "5-hour"
    assert merged["primary"]["status"] == "rate_limit_reached"
    assert merged["secondary"]["used_percent"] == 5.0
    changed = merge_codex_windows(known, [window("primary", 50.0, 200, label="Y")])
    assert changed[0]["used_percent"] == 50.0 and changed[0]["resets_at"] == 200


CODEX_SERVER = """
import json, sys
mode = {mode!r}
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        if mode == "init-error":
            print(json.dumps({{"id": 1, "error": {{"message": "bad init"}}}}), flush=True)
            continue
        if mode == "init-silent-exit":
            sys.exit(0)
        print("not json", flush=True)
        print("[1]", flush=True)
        print("", flush=True)
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
    elif msg.get("method") == "account/rateLimits/read":
        if mode == "auth":
            print(json.dumps({{"id": 2, "error": {{"message": "authentication required"}}}}),
                  flush=True)
        elif mode == "hang":
            import time
            time.sleep(30)
        elif mode == "empty":
            print(json.dumps({{"id": 2, "result": {{"rateLimits": {{}}}}}}), flush=True)
        else:
            update = {{"method": "account/rateLimits/updated", "params": {{"rateLimits":
                {{"primary": {{"usedPercent": 77}}}}}}}}
            print(json.dumps(update), flush=True)
            print(json.dumps({{"method": "account/rateLimits/updated", "params": 3}}), flush=True)
            print(json.dumps({{"id": 2, "result": {payload!r}}}), flush=True)
"""


def install_codex(fake_cli: Fake, mode: str = "ok", payload: Any = None) -> None:
    body = CODEX_SERVER.format(mode=mode, payload=payload or codex_payload()).replace("'", '"')
    fake_cli("codex", f"assert sys.argv[1:] == ['app-server']\n{body}")


def test_read_codex_usage_reads_and_merges_updates(fake_cli: Fake) -> None:
    install_codex(fake_cli)
    snap = read_codex_usage()
    assert snap["status"] == "ok" and snap["source"] == "codex app-server"
    by_id = {w["id"]: w for w in snap["windows"]}
    assert by_id["primary"]["used_percent"] == 77.0  # the update arrived before the answer
    assert by_id["secondary"]["used_percent"] == 40.0


def test_read_codex_usage_partial(fake_cli: Fake) -> None:
    payload = {"rateLimits": {"secondary": {"windowDurationMins": 300}}}
    install_codex(fake_cli, payload=payload)
    assert read_codex_usage()["status"] == "partial"


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("init-error", "bad init"),
        ("init-silent-exit", "did not initialize"),
        ("auth", "authentication required"),
        ("empty", "no rate-limit windows"),
        ("hang", "timed out"),
    ],
)
def test_read_codex_usage_failures_are_unknown(fake_cli: Fake, mode: str, message: str) -> None:
    install_codex(fake_cli, mode)
    snap = read_codex_usage(timeout=2)
    assert snap["status"] == "unknown" and snap["windows"] == []
    assert message in snap["note"]


def test_read_codex_usage_without_the_cli(fake_cli: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    assert read_codex_usage()["status"] == "unavailable"
    install_codex(fake_cli)
    monkeypatch.setattr(agent_usage.subprocess, "Popen", _refuse)
    assert "Could not start" in read_codex_usage()["note"]


def _refuse(*_args: Any, **_kwargs: Any) -> None:
    raise PermissionError("denied")


def test_read_codex_usage_broken_pipe(fake_cli: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    install_codex(fake_cli)

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise BrokenPipeError("gone")

    monkeypatch.setattr(agent_usage, "_read_jsonrpc_until", broken)
    assert "communication failed" in read_codex_usage()["note"]


# ---- agy -------------------------------------------------------------------

AGY_JSON = {
    "response": "text",
    "command": {
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "id": "gemini-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0.25,
                            "reset_time": "2026-12-13T04:24:08Z",
                        },
                        {
                            "id": "gemini-5h",
                            "window": "5h",
                            "disabled": True,
                            "remaining_fraction": 0.9,
                        },
                    ],
                },
                {
                    "name": "Claude",
                    "buckets": [
                        {"window": "weekly", "name": "W"},
                        "junk",
                    ],
                },
                "junk",
            ]
        }
    },
}


def test_parse_agy_usage_json() -> None:
    windows = parse_agy_usage(json.dumps(AGY_JSON))
    assert [(w["id"], w["used_percent"], w["disabled"]) for w in windows] == [
        ("gemini-weekly", 75.0, False),
        ("gemini-5h", None, True),
        ("weekly", None, False),
    ]
    assert windows[0]["label"] == "Gemini Models · Weekly"
    assert windows[0]["resets_at"] == 1797135848
    assert windows[2]["id"] == "weekly"
    single = {"command": {"data": {"groups": [{"buckets": [{"window": "5h"}]}]}}}
    only = parse_agy_usage(json.dumps(single))
    assert only[0]["label"] == "5-hour" and only[0]["id"] == "5h"


def test_parse_agy_usage_text_and_garbage() -> None:
    text = "Gemini\tWeekly Limit Remaining\t30%\t2026-12-13T04:24:08Z\nGemini\t5h\tdisabled\t\nx\ny"
    windows = parse_agy_usage(json.dumps({"response": text}))
    assert [(w["used_percent"], w["disabled"]) for w in windows] == [(70.0, False), (None, True)]
    plain = parse_agy_usage("\tNamed\t55%\n\tOdd\tn/a%")
    assert [w["used_percent"] for w in plain] == [45.0, None]
    assert plain[0]["label"] == "Named"
    assert parse_agy_usage("[1]") == []
    assert parse_agy_usage('{"response": ""}') == []
    assert parse_agy_usage('{"command": {"data": {"groups": [{"buckets": []}]}}}') == []
    assert parse_agy_usage('{"command": {"data": {"groups": "x"}}, "response": "a\\tb\\t5%"}')


def test_read_agy_usage(fake_cli: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    assert read_agy_usage()["status"] == "unavailable"
    fake_cli("agy", f"assert sys.argv[1:] == ['usage', '--json']\nprint({json.dumps(AGY_JSON)!r})")
    snap = read_agy_usage()
    assert snap["status"] == "partial" and snap["source"] == "agy usage"
    fake_cli("agy", "print(json.dumps({'response': 'G\\tW\\t10%\\t'}))")
    assert read_agy_usage()["status"] == "ok"
    fake_cli("agy", "print('nothing useful')")
    assert "no usage windows" in read_agy_usage()["note"]
    fake_cli("agy", "sys.exit('not signed in')")
    assert "not signed in" in read_agy_usage()["note"]
    fake_cli("agy", "sys.exit(3)")
    assert "exit 3" in read_agy_usage()["note"]
    fake_cli("agy", "time.sleep(30)")
    assert "timed out" in read_agy_usage(timeout=1)["note"]
    monkeypatch.setattr(agent_usage.subprocess, "Popen", _refuse)
    assert "Could not start" in read_agy_usage()["note"]


# ---- Claude ----------------------------------------------------------------


def test_parse_claude_rate_limit_event() -> None:
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "allowed",
            "rateLimitType": "five_hour",
            "utilization": 0.49,
            "resetsAt": 111,
            "unifiedWindows": {
                "five_hour": {"utilization": 0.5, "resetsAt": 111},
                "seven_day": {"utilization": 11, "resetsAt": 222},
                "empty": {},
                "junk": 1,
            },
        },
    }
    windows = parse_claude_rate_limit_event(event)
    assert [(w["id"], w["used_percent"], w["resets_at"]) for w in windows] == [
        ("five_hour", 50.0, 111),
        ("seven_day", 11.0, 222),
    ]
    only_type = {
        "type": "rate_limit_event",
        "rate_limit_info": {"rateLimitType": "seven_day", "utilization": 0.1, "resetsAt": 5},
    }
    assert parse_claude_rate_limit_event(only_type)[0]["used_percent"] == 10.0
    bare = {"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour"}}
    assert parse_claude_rate_limit_event(bare) == []
    assert parse_claude_rate_limit_event({"type": "other"}) == []
    assert parse_claude_rate_limit_event({"type": "rate_limit_event"}) == []


def test_parse_claude_statusline_payload() -> None:
    payload = {
        "rate_limits": {
            "five_hour": {"used_percentage": 24.5, "resets_at": 5},
            "seven_day": {"resets_at": 9},
            "none": {},
            "bad": 1,
        }
    }
    windows = parse_claude_statusline_payload(payload)
    assert [(w["id"], w["used_percent"], w["resets_at"]) for w in windows] == [
        ("five_hour", 24.5, 5),
        ("seven_day", None, 9),
    ]
    assert parse_claude_statusline_payload({"rate_limits": 3}) == []
    assert parse_claude_statusline_payload({}) == []


def test_claude_usage_is_unknown_until_a_turn(config_dir: Path, fake_cli: Fake) -> None:
    assert read_claude_usage(config_dir)["status"] == "unavailable"
    fake_cli("claude", "pass")
    snap = read_claude_usage(config_dir)
    assert snap["status"] == "unknown" and snap["windows"] == []
    path = claude_usage_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert read_claude_usage(config_dir)["status"] == "unknown"
    junk = {"windows": [1, {"label": "no id"}, {"id": "seven_day", "used_percent": 4}]}
    path.write_text(json.dumps(junk), encoding="utf-8")
    kept = record_claude_usage(config_dir, [window("five_hour", 1.0, 1)])
    assert sorted(w["id"] for w in kept["windows"]) == ["five_hour", "seven_day"]
    path.write_text('{"windows": []}', encoding="utf-8")
    assert read_claude_usage(config_dir)["status"] == "unknown"


def test_record_claude_usage_merges(config_dir: Path, fake_cli: Fake) -> None:
    fake_cli("claude", "pass")
    first = record_claude_usage(config_dir, [window("five_hour", 20.0, 100, label="5-hour")])
    assert first["status"] == "partial" and "may be absent" in first["note"]
    second = record_claude_usage(
        config_dir,
        [
            window("five_hour", None, None, label=""),
            window("seven_day", 3.0, 200, label="7-day", status="ok"),
            {"label": "no id"},
        ],
        source="claude statusline",
    )
    by_id = {w["id"]: w for w in second["windows"]}
    assert by_id["five_hour"]["used_percent"] == 20.0 and by_id["five_hour"]["resets_at"] == 100
    assert by_id["five_hour"]["label"] == "5-hour"
    assert second["status"] == "ok" and second["source"] == "claude statusline"
    assert second["note"] == ""
    path = claude_usage_path(config_dir)
    path.write_text("{broken", encoding="utf-8")  # a damaged file is replaced, not trusted
    third = record_claude_usage(config_dir, [window("seven_day", 1.0, 1)])
    assert [w["id"] for w in third["windows"]] == ["seven_day"]
    gaps = record_claude_usage(config_dir, [window("five_hour", None, 5)])
    assert gaps["status"] == "partial"


def test_statusline_helper_writes_only_leafgits_file(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = json.loads(claude_statusline_settings(config_dir))
    command = settings["statusLine"]["command"]
    assert settings["statusLine"]["type"] == "command"

    def feed(text: str) -> None:
        subprocess.run([command], input=text, text=True, check=True, capture_output=True)

    out = claude_usage_path(config_dir)
    feed("")
    feed("{broken")
    feed("[]")
    feed(json.dumps({"rate_limits": {}}))
    feed(json.dumps({"rate_limits": {"x": 1, "five_hour": {}}}))
    assert not out.exists()
    feed(json.dumps({"rate_limits": {"five_hour": {"used_percentage": 140, "resets_at": 5}}}))
    feed(json.dumps({"rate_limits": {"seven_day": {"used_percentage": 3.25, "resets_at": 9.0}}}))
    data = json.loads(out.read_text(encoding="utf-8"))
    by_id = {w["id"]: w for w in data["windows"]}
    assert by_id["five_hour"]["used_percent"] == 100.0 and by_id["seven_day"]["resets_at"] == 9
    assert by_id["seven_day"]["label"] == "7-day"
    out.write_text("{broken", encoding="utf-8")
    feed(json.dumps({"rate_limits": {"custom_key": {"resets_at": 4}}}))
    assert json.loads(out.read_text(encoding="utf-8"))["windows"][0]["label"] == "custom key"
    assert not (tmp_path / "home" / ".claude").exists()


# ---- the chat turn ---------------------------------------------------------


def test_claude_reply_extracts_text_and_limits() -> None:
    lines = [
        {"type": "system"},
        {
            "type": "rate_limit_event",
            "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.2}}},
        },
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "partial"}, 1]}},
        {"type": "assistant", "message": {"content": "x"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": " "}]}},
        {"type": "result", "result": " final "},
    ]
    text = "noise\n" + "\n".join(json.dumps(line) for line in lines)
    seen: list[list[dict[str, Any]]] = []
    assert agent_runner._claude_reply(text, on_usage=seen.append) == "final"
    assert seen[0][0]["used_percent"] == 20.0
    no_result = "\n".join(json.dumps(line) for line in lines[2:3] + lines[2:3])
    assert agent_runner._claude_reply(no_result) == "partial\npartial"
    assert agent_runner._claude_reply("plain text") == "plain text"
    quiet = json.dumps({"type": "result", "result": "r"})
    assert agent_runner._claude_reply(quiet, on_usage=seen.append) == "r"
    assert len(seen) == 1


def test_run_agent_streams_claude_and_reports_usage(fake_cli: Fake, tmp_path: Path) -> None:
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {"unifiedWindows": {"seven_day": {"utilization": 0.3, "resetsAt": 7}}},
    }
    body = (
        "assert '--output-format' in sys.argv and 'stream-json' in sys.argv\n"
        f"print(json.dumps({event!r}))\n"
        "print(json.dumps({'type': 'result', 'result': 'hello'}))"
    )
    fake_cli("claude", body)
    seen: list[list[dict[str, Any]]] = []
    uid = "0" * 31 + "1"
    assert agent_runner.run_agent("claude", "hi", tmp_path, session_uid=uid, on_usage=seen.append)
    assert seen[0][0]["id"] == "seven_day"
    # selection edits and suggestions stay plain text
    fake_cli("claude", "assert '--output-format' not in sys.argv\nprint('plain')")
    assert agent_runner.run_agent("claude", "p", tmp_path, mode="text") == "plain"


# ---- the tracker and the API -----------------------------------------------


def test_tracker_caches_and_refreshes(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch, fake_cli: Fake
) -> None:
    fake_cli("claude", "pass")
    calls: list[str] = []

    def fake_codex() -> dict[str, Any]:
        calls.append("codex")
        return {"provider": "codex", "status": "ok", "windows": [], "note": ""}

    def fake_agy() -> dict[str, Any]:
        calls.append("agy")
        return {"provider": "agy", "status": "ok", "windows": [], "note": ""}

    monkeypatch.setattr(agent_usage, "read_codex_usage", fake_codex)
    monkeypatch.setattr(agent_usage, "read_agy_usage", fake_agy)
    tracker = AgentUsageTracker(config_dir, ttl=60)
    first = tracker.snapshot()
    assert list(first["agents"]) == ["claude", "codex", "agy"]
    assert sorted(calls) == ["agy", "codex"]
    tracker.snapshot(providers=("codex", "agy", "bogus"))
    assert len(calls) == 2  # served from the cache
    tracker.snapshot(refresh=True)
    assert len(calls) == 4
    expired = AgentUsageTracker(config_dir, ttl=0)
    expired.get("codex")
    expired.get("codex")
    assert len(calls) == 6
    assert tracker.get("codex")["provider"] == "codex" and len(calls) == 6
    assert tracker.get("agy", refresh=True)["provider"] == "agy" and len(calls) == 7
    assert tracker.get("claude")["status"] == "unknown"
    recorded = tracker.record_claude([window("five_hour", 9.0, 3)])
    assert recorded["windows"][0]["used_percent"] == 9.0
    assert tracker.snapshot(providers=("claude",))["agents"]["claude"]["windows"]


def test_usage_endpoint_and_chat_turn_record_claude(
    config_dir: Path, sample_git_repo: Path, fake_cli: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.6, "resetsAt": 9}}},
    }
    fake_cli(
        "claude",
        f"print(json.dumps({event!r}))\nprint(json.dumps({{'type':'result','result':'ok'}}))",
    )
    monkeypatch.setenv("LEAFGIT_AUTH_TOKEN", "")
    registry = ProjectRegistry(config_dir=config_dir)
    registry.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    registry.set_active("paper")
    with TestClient(create_app(config_dir=config_dir)) as client:
        sid = client.post(
            "/api/agent/sessions",
            json={
                "agent_name": "claude",
                "session_title": "t",
                "user_intent": "",
                "agent_response_summary": "",
            },
        ).json()["id"]
        body = {"prompt": "hi", "run": True, "session_id": sid}
        assert client.post("/api/remote-sync/dispatch", json=body).json()["running"]
        for _ in range(500):
            claude = client.get("/api/agent/usage", params={"refresh": "true"}).json()["agents"][
                "claude"
            ]
            if claude["windows"]:
                break
            time.sleep(0.02)
        assert claude["windows"][0]["used_percent"] == 60.0
        assert set(client.get("/api/agent/usage").json()["agents"]) == {"claude", "codex", "agy"}


def test_rpc_read_handles_split_chunk_without_newline() -> None:
    """Covering agent_usage._rpc_read branch 305->294 when a chunk arrives without '\\n'."""
    import os
    import threading
    from types import SimpleNamespace

    from leafgit import agent_usage

    r_fd, w_fd = os.pipe()
    r_file = os.fdopen(r_fd, "rb", buffering=0)

    def writer() -> None:
        os.write(w_fd, b'{"id": 7, ')
        time.sleep(0.05)
        os.write(w_fd, b'"result": {"ok": true}}\n')
        os.close(w_fd)

    t = threading.Thread(target=writer)
    t.start()
    try:
        proc = SimpleNamespace(stdout=r_file)
        msg = agent_usage._read_jsonrpc_until(proc, 7, time.monotonic() + 5.0, [])  # type: ignore[arg-type]
        assert msg == {"id": 7, "result": {"ok": True}}
    finally:
        t.join(timeout=2.0)
        r_file.close()
