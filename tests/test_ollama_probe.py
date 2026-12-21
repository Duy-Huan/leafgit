"""Tests for Ollama multi-host probe, CLI fallback, streaming thinking/Stop, and live daemon."""

from __future__ import annotations

import errno
import io
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leafgit import model_scanner, ollama_client
from leafgit.agent_runner import AgentError
from leafgit.agent_stream import AgentEvent
from leafgit.registry import ProjectRegistry
from leafgit.web.app import create_app


class _StreamResponse:
    def __init__(self, lines: list[dict[str, Any] | str]) -> None:
        self._lines = [
            (json.dumps(x) if isinstance(x, dict) else x).encode("utf-8") + b"\n" for x in lines
        ]
        self._idx = 0

    def readline(self) -> bytes:
        if self._idx >= len(self._lines):
            return b""
        chunk = self._lines[self._idx]
        self._idx += 1
        return chunk

    def __enter__(self) -> _StreamResponse:
        return self

    def __exit__(self, *args: object) -> None:
        pass


class _BytesResponse:
    def __init__(self, payload: Any) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _BytesResponse:
        return self

    def __exit__(self, *args: object) -> None:
        pass


def test_candidate_hosts_gateway_and_error_formatting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ollama_client.normalize_ollama_url("  ") == ""
    assert ollama_client.normalize_ollama_url("10.0.0.2:11434/") == "http://10.0.0.2:11434"

    # Gateway parser: valid IPv4 default route, bad hex, loopback, missing file
    route = tmp_path / "route"
    route.write_text(
        "Iface\tDestination\tGateway\tFlags\n"
        "eth0\t00000000\tZZBADHEX\t0003\n"
        "eth0\t00000000\t0102\t0003\n"
        "eth0\t00000000\t0100007F\t0003\n"
        "eth0\t00000000\t0100580A\t0003\n",
        encoding="utf-8",
    )
    assert ollama_client._container_gateway_host(route) == "http://10.88.0.1:11434"
    assert ollama_client._container_gateway_host(tmp_path / "missing") is None
    route.write_text("Iface\tDestination\tGateway\neth0\t01000000\t0100580A\n", encoding="utf-8")
    assert ollama_client._container_gateway_host(route) is None

    monkeypatch.setenv("OLLAMA_HOST", "http://bad-host:11434")
    monkeypatch.setattr(ollama_client, "_container_gateway_host", lambda: "http://10.88.0.1:11434")
    hosts = ollama_client.candidate_hosts("http://custom:11434")
    assert hosts[0] == "http://custom:11434"
    assert hosts[1] == "http://bad-host:11434"
    assert "http://127.0.0.1:11434" in hosts
    assert "http://host.containers.internal:11434" in hosts
    assert "http://10.88.0.1:11434" in hosts
    # Duplicate configured_url is deduplicated cleanly
    dedup = ollama_client.candidate_hosts("http://127.0.0.1:11434")
    assert dedup.count("http://127.0.0.1:11434") == 1

    # Error formatter branches
    assert (
        ollama_client._format_url_error(
            urllib.error.HTTPError("http://x", 502, "Bad", {}, io.BytesIO(b""))
        )
        == "HTTP 502"
    )
    assert "errno" in ollama_client._format_url_error(
        urllib.error.URLError(OSError(errno.ECONNREFUSED, "refused"))
    )
    assert "dns" in ollama_client._format_url_error(urllib.error.URLError("dns"))
    assert ollama_client._format_url_error(TimeoutError()) == "timed out"
    assert "errno" in ollama_client._format_url_error(OSError(errno.EHOSTUNREACH, "no route"))
    assert ollama_client._format_url_error(ValueError("bad json")) == "bad json"


def test_probe_hosts_alternate_host_and_cli_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://wrong-host:11434")
    monkeypatch.setattr(ollama_client, "_container_gateway_host", lambda: None)

    # Alternate host succeeds when primary OLLAMA_HOST fails
    def fake_open(req: Any, timeout: float = 0) -> _BytesResponse:
        if "host.containers.internal" in req.full_url:
            return _BytesResponse({"models": [{"name": "qwen2.5:0.5b", "size": 400_000_000}]})
        raise urllib.error.URLError(OSError(errno.ECONNREFUSED, "Connection refused"))

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fake_open)
    diag = ollama_client.probe_hosts(timeout=0.5, retries=1, cli_path="/usr/bin/ollama")
    assert diag["reachable"] and diag["status"] == "available"
    assert diag["active_host"] == "http://host.containers.internal:11434"
    assert diag["models"][0]["id"] == "qwen2.5:0.5b"
    assert not diag["cli_fallback_used"]
    assert any("wrong-host" in a["host"] for a in diag["attempts"])

    # All HTTP hosts fail -> `ollama list` CLI fallback succeeds
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(urllib.error.URLError("refused")),
    )
    monkeypatch.setattr(
        ollama_client.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            0,
            "NAME                 ID              SIZE      MODIFIED\n"
            "\n"
            "qwen2.5:0.5b         a8b0c5157701    397 MB    2 minutes ago\n"
            "tiny-only\n",
            "",
        ),
    )
    diag_cli = ollama_client.probe_hosts(timeout=0.2, retries=0, cli_path="/usr/bin/ollama")
    assert diag_cli["reachable"] and diag_cli["cli_fallback_used"]
    assert [m["id"] for m in diag_cli["models"]] == ["qwen2.5:0.5b", "tiny-only"]

    # CLI fallback returns error or raises OSError -> concrete unreachable reason
    monkeypatch.setattr(
        ollama_client.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, "", "Error: daemon down"),
    )
    diag_down = ollama_client.probe_hosts(timeout=0.2, retries=0, cli_path="/usr/bin/ollama")
    assert not diag_down["reachable"] and diag_down["status"] == "offline"
    assert diag_down["reason"].startswith("unreachable: http://wrong-host:11434")

    monkeypatch.setattr(
        ollama_client.subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no exec")),
    )
    assert ollama_client._cli_list_models("/bad/ollama")[0] is False

    # Missing CLI -> cli_missing
    diag_missing = ollama_client.probe_hosts(timeout=0.2, retries=0, cli_path="")
    assert diag_missing["status"] == "missing_cli" and diag_missing["reason"] == "cli_missing"

    # find_ollama_cli finds user-local binary when PATH lacks ollama
    home = tmp_path / "home"
    local_bin = home / ".local" / "ollama" / "bin" / "ollama"
    local_bin.parent.mkdir(parents=True)
    local_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    local_bin.chmod(0o755)
    monkeypatch.setattr(ollama_client.shutil, "which", lambda _n: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    assert ollama_client.find_ollama_cli(include_user_local=True) == str(local_bin)
    assert ollama_client.find_ollama_cli(include_user_local=False) is None
    local_bin.unlink()
    assert ollama_client.find_ollama_cli(include_user_local=True) is None
    monkeypatch.setattr(ollama_client.shutil, "which", lambda _n: "/usr/bin/ollama")
    assert ollama_client.find_ollama_cli() == "/usr/bin/ollama"

    # diagnose_ollama delegates to probe_hosts with CLI fallback enabled
    monkeypatch.setattr(
        ollama_client,
        "probe_hosts",
        lambda **kw: {"status": "ok", "models": ["qwen2.5:0.5b"], "kw": kw},
    )
    diag_helper = ollama_client.diagnose_ollama(
        configured_url="http://127.0.0.1:11434",
        timeout=0.2,
    )
    assert diag_helper["status"] == "ok" and diag_helper["kw"]["use_cli_fallback"] is True


def test_ollama_streaming_thinking_retry_stop_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Live NDJSON streaming with thinking + content + usage + invalid line skipped
    events: list[AgentEvent] = []
    tokens: list[dict[str, int]] = []
    stream_lines: list[dict[str, Any] | str] = [
        "not json",
        "[1, 2]",
        {"message": {"role": "assistant", "thinking": "Step A. "}, "done": False},
        {"message": {"role": "assistant", "thinking": "Step B."}, "done": False},
        {"message": {"role": "assistant", "content": "Hello "}, "done": False},
        {
            "message": {"role": "assistant", "content": "world!"},
            "done": False,
        },
        {
            "done": False,
            "prompt_eval_count": 30,
            "eval_count": 12,
        },
    ]
    seen_req: list[dict[str, Any]] = []

    def fake_stream(req: Any, timeout: float = 0) -> _StreamResponse:
        seen_req.append(json.loads(req.data.decode("utf-8")))
        return _StreamResponse(stream_lines)

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", fake_stream)
    reply = ollama_client.run_ollama_turn(
        "Say hi",
        tmp_path,
        model="qwen2.5:0.5b",
        mode="ask",
        system_prompt="Rules block",
        configured_url="http://127.0.0.1:11434",
        on_event=events.append,
        on_tokens=tokens.append,
    )
    assert reply == "Hello world!"
    assert seen_req[0]["stream"] is True and seen_req[0]["think"] is True
    assert "Rules block" in seen_req[0]["messages"][0]["content"]
    assert "".join(e.text for e in events if e.kind == "thinking") == "Step A. Step B."
    assert tokens[-1]["context_tokens"] == 42

    # 2. HTTP 400 on `think: true` -> automatic retry without `think`
    calls = {"n": 0}

    def retry_no_think(req: Any, timeout: float = 0) -> _StreamResponse:
        calls["n"] += 1
        body = json.loads(req.data.decode("utf-8"))
        if calls["n"] == 1:
            assert "think" in body
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {}, io.BytesIO(b"model does not support thinking")
            )
        assert "think" not in body
        return _StreamResponse(
            [
                {
                    "message": {"content": "No-think reply"},
                    "done": True,
                    "prompt_eval_count": 5,
                    "eval_count": 3,
                }
            ]
        )

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", retry_no_think)
    assert (
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b", mode="ask")
        == "No-think reply"
    )

    # Retry error branches (HTTP error and URL error on retry)
    calls["n"] = 0

    def retry_http_fail(req: Any, timeout: float = 0) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad", {}, io.BytesIO(b"think unsupported")
            )
        raise urllib.error.HTTPError(req.full_url, 500, "Boom", {}, io.BytesIO(b"server err"))

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", retry_http_fail)
    with pytest.raises(AgentError, match="HTTP 500"):
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b")

    calls["n"] = 0

    def retry_url_fail(req: Any, timeout: float = 0) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad", {}, io.BytesIO(b"think unsupported")
            )
        raise urllib.error.URLError("dropped")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", retry_url_fail)
    with pytest.raises(AgentError, match="request failed"):
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b")

    # 3. Stop via cancel_event preserves partial text
    cancel = threading.Event()

    class _CancelMidStream(_StreamResponse):
        def readline(self) -> bytes:
            if self._idx == 1:
                cancel.set()
            return super().readline()

    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _CancelMidStream(
            [
                {"message": {"content": "Part 1"}, "done": False},
                {"message": {"content": "Part 2"}, "done": True},
            ]
        ),
    )
    stopped_reply = ollama_client.run_ollama_turn(
        "hi", tmp_path, model="qwen2.5:0.5b", cancel_event=cancel
    )
    assert "Part 1" in stopped_reply and "_(stopped)_" in stopped_reply

    # Stop before any text
    cancel.set()
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse([{"message": {"content": "x"}, "done": True}]),
    )
    assert (
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b", cancel_event=cancel)
        == "_(stopped)_"
    )

    # 4. max_wall cap preserves partial text and handles empty partial
    ticks = iter([0.0, 0.1, 20.0])
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse(
            [
                {"message": {"content": "Before cap"}, "done": False},
                {"message": {"content": "After cap"}, "done": True},
            ]
        ),
    )
    cap_reply = ollama_client.run_ollama_turn(
        "hi", tmp_path, model="qwen2.5:0.5b", max_wall=10.0, clock=lambda: next(ticks)
    )
    assert "Before cap" in cap_reply and "exceeded max runtime" in cap_reply

    ticks2 = iter([0.0, 20.0])
    assert "exceeded max runtime" in ollama_client.run_ollama_turn(
        "hi", tmp_path, model="qwen2.5:0.5b", max_wall=10.0, clock=lambda: next(ticks2)
    )

    # 5. Mid-stream network error: preserves partial output or raises when empty
    class _MidFailStream:
        def __init__(self, emit_first: bool) -> None:
            self._n = 0
            self._emit_first = emit_first

        def readline(self) -> bytes:
            self._n += 1
            if self._n == 1 and self._emit_first:
                return json.dumps({"message": {"content": "partial net"}}).encode("utf-8") + b"\n"
            raise TimeoutError("stream stalled")

        def __enter__(self) -> _MidFailStream:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(
        ollama_client.urllib.request, "urlopen", lambda *_a, **_kw: _MidFailStream(True)
    )
    assert "partial net" in ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b")

    monkeypatch.setattr(
        ollama_client.urllib.request, "urlopen", lambda *_a, **_kw: _MidFailStream(False)
    )
    with pytest.raises(AgentError, match="request failed"):
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b")

    # Auto-pick with configured_url
    monkeypatch.setattr(
        ollama_client,
        "list_local_models",
        lambda configured_url="": (True, [{"id": "m-auto", "label": "m-auto"}]),
    )
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse([{"message": {"content": "ok"}, "done": True}]),
    )
    assert (
        ollama_client.run_ollama_turn("hi", tmp_path, configured_url="http://127.0.0.1:11434")
        == "ok"
    )

    # _BytesResponse with blank lines exercises _iter_json_lines non-readline empty-line skip
    class _BlankLinesResp:
        def read(self) -> bytes:
            return b'\n\n{"message": {"content": "clean"}}\n\n'

        def __enter__(self) -> _BlankLinesResp:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    monkeypatch.setattr(
        ollama_client.urllib.request, "urlopen", lambda *_a, **_kw: _BlankLinesResp()
    )
    assert ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b") == "clean"


def test_ollama_empty_reply_recovery_stream_error_and_response_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. NDJSON HTTP 200 stream error surfaces explicit AgentError instead of "empty reply"
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse([{"error": "model requires more system memory"}]),
    )
    with pytest.raises(AgentError, match="model requires more system memory"):
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen3:8b", mode="ask")

    # 2. Thinking-only pass on think=True automatically retries with think=False and succeeds
    seen_think: list[Any] = []

    def think_only_then_answer(req: Any, timeout: float = 0) -> _StreamResponse:
        body = json.loads(req.data.decode("utf-8"))
        seen_think.append(body.get("think"))
        if len(seen_think) == 1:
            return _StreamResponse(
                [
                    {"message": {"role": "assistant", "thinking": "Reasoning..."}, "done": False},
                    {"message": {"role": "assistant", "content": ""}, "done": True},
                ]
            )
        return _StreamResponse(
            [
                {
                    "message": {"role": "assistant", "content": "Final answer"},
                    "done": True,
                    "prompt_eval_count": 10,
                    "eval_count": 5,
                }
            ]
        )

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", think_only_then_answer)
    ev_retry: list[AgentEvent] = []
    assert (
        ollama_client.run_ollama_turn(
            "Explain", tmp_path, model="qwen3:8b", mode="ask", on_event=ev_retry.append
        )
        == "Final answer"
    )
    assert seen_think == [True, False]
    assert any(e.kind == "thinking" and "Reasoning" in e.text for e in ev_retry)
    assert any(e.kind == "text" and "Final answer" in e.text for e in ev_retry)

    # 3. Both passes return empty content, but thinking was captured -> falls back to thinking
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse(
            [{"message": {"role": "assistant", "thinking": "Direct thought reply"}, "done": True}]
        ),
    )
    ev_fb: list[AgentEvent] = []
    assert (
        ollama_client.run_ollama_turn(
            "Explain", tmp_path, model="deepseek-r1:7b", mode="ask", on_event=ev_fb.append
        )
        == "Direct thought reply"
    )
    assert any(e.kind == "text" and e.text == "Direct thought reply" for e in ev_fb)
    # Same fallback with on_event=None (exercises non-event branch)
    assert (
        ollama_client.run_ollama_turn("Explain", tmp_path, model="deepseek-r1:7b", mode="ask")
        == "Direct thought reply"
    )

    # 4. Retry pass raises AgentError after thinking was captured -> preserves thinking fallback
    attempt = {"n": 0}

    def think_then_retry_err(req: Any, timeout: float = 0) -> _StreamResponse:
        attempt["n"] += 1
        if attempt["n"] == 1:
            return _StreamResponse(
                [{"message": {"role": "assistant", "thinking": "Saved thought"}, "done": True}]
            )
        raise urllib.error.URLError("retry dropped")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", think_then_retry_err)
    assert (
        ollama_client.run_ollama_turn("Explain", tmp_path, model="deepseek-r1:7b", mode="ask")
        == "Saved thought"
    )

    # 5. Retry pass raises AgentError when NO thinking was captured -> re-raises error
    attempt["n"] = 0

    def empty_then_retry_err(req: Any, timeout: float = 0) -> _StreamResponse:
        attempt["n"] += 1
        if attempt["n"] == 1:
            return _StreamResponse(
                [{"message": {"role": "assistant", "content": ""}, "done": True}]
            )
        raise urllib.error.URLError("retry dropped")

    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", empty_then_retry_err)
    with pytest.raises(AgentError, match="request failed"):
        ollama_client.run_ollama_turn("Explain", tmp_path, model="qwen3:8b", mode="ask")

    # 6. Top-level `response` field fallback when `message` is absent
    monkeypatch.setattr(
        ollama_client.urllib.request,
        "urlopen",
        lambda *_a, **_kw: _StreamResponse([{"response": "Proxy answer", "done": True}]),
    )
    assert (
        ollama_client.run_ollama_turn("hi", tmp_path, model="qwen2.5:0.5b", mode="ask")
        == "Proxy answer"
    )


def test_ollama_diagnose_endpoint_and_cli_liveness_probe(
    config_dir: Path, sample_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = ProjectRegistry(config_dir=config_dir)
    reg.add_project(name="paper", local_path=sample_git_repo, overleaf_id="local_only")
    reg.set_active("paper")

    monkeypatch.setattr(
        ollama_client,
        "diagnose_ollama",
        lambda configured_url="": {
            "reachable": True,
            "status": "available",
            "active_host": configured_url or "http://127.0.0.1:11434",
            "models": [{"id": "qwen2.5:0.5b", "label": "qwen2.5:0.5b"}],
            "reason": "",
            "attempts": [],
            "cli_path": "/usr/bin/ollama",
            "cli_fallback_used": False,
        },
    )
    with TestClient(create_app(config_dir=config_dir)) as client:
        r1 = client.get("/api/agent/ollama/diagnose")
        assert r1.status_code == 200 and r1.json()["status"] == "available"
        r2 = client.get("/api/agent/ollama/diagnose?url=http://10.0.0.9:11434")
        assert r2.status_code == 200 and r2.json()["active_host"] == "http://10.0.0.9:11434"

    # CLI binary liveness probe: broken binary -> status == "broken_cli", cached hit
    broken = tmp_path / "broken_cli"
    broken.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    broken.chmod(0o755)
    model_scanner._PROBE_CACHE.clear()
    assert model_scanner.probe_cli_binary(str(broken), ttl=60.0) == (False, "")
    assert model_scanner.probe_cli_binary(str(broken), ttl=60.0) == (False, "")  # cached
    assert model_scanner.probe_cli_binary("/nonexistent/binary", ttl=0.0) == (False, "")

    scanner = model_scanner.ModelScanner(ttl=0)
    monkeypatch.setattr(
        model_scanner.shutil, "which", lambda p: str(broken) if p == "claude" else None
    )
    monkeypatch.setattr(model_scanner, "_discover_claude_models", lambda: [])
    assert scanner.scan_provider("claude")["status"] == "broken_cli"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_real_ollama_integration_if_installed(tmp_path: Path) -> None:
    """Real integration test against installed Ollama + local model (skips cleanly if absent)."""
    cli = ollama_client.find_ollama_cli(include_user_local=True)
    if not cli:
        pytest.skip("Ollama binary not installed")
    models_root = Path.home() / ".ollama" / "models" / "manifests"
    if not models_root.is_dir() or not any(models_root.rglob("*")):
        pytest.skip("No pre-pulled Ollama models present")

    port = _free_port()
    host = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env["OLLAMA_HOST"] = f"127.0.0.1:{port}"
    proc = subprocess.Popen(
        [cli, "serve"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        ready = False
        for _ in range(60):
            diag = ollama_client.diagnose_ollama(configured_url=host, timeout=1.0)
            if diag["reachable"] and diag["models"]:
                ready = True
                break
            time.sleep(0.2)
        if not ready:
            pytest.skip("Could not start local Ollama daemon in sandbox")

        model_id = diag["models"][0]["id"]
        events: list[AgentEvent] = []
        reply = ollama_client.run_ollama_turn(
            "Reply with the single word OK.",
            tmp_path,
            model=model_id,
            mode="ask",
            configured_url=host,
            timeout=60,
            on_event=events.append,
        )
        assert reply.strip()
        assert any(e.kind == "text" for e in events)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, 15)
            proc.wait(timeout=5)
